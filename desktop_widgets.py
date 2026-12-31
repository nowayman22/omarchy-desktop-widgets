#!/usr/bin/env python3
"""Desktop-layer weather, status, currency, DeepSeek, disk, app, calendar,
matrix rain, battery, YouTube, to-do, analog clock, network, media, Pomodoro
and system mixer widgets.

Sixteen layer-shell surfaces are created per monitor on the Hyprland "bottom"
layer: above the wallpaper, below normal windows, visible on every workspace.
They drift like bubbles with spring, damping and collision physics, settle
still when movement dies down, and can be dragged with the mouse. Animation
pauses while an application is visible on the active workspace. A small
bottom-center control toggles the bubble effect, restores presets and exposes
a gear options panel. Everything is drawn with alpha equal to the configured
opacity.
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
import random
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

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None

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
TODO_PATH = SCRIPT_DIR / "todos.json"
NOTES_PATH = SCRIPT_DIR / "notes.json"
THEME_COLORS_PATH = (
    Path.home() / ".config" / "omarchy" / "current" / "theme" / "colors.toml"
)
CACHE_DIR = Path.home() / ".cache" / "omarchy-desktop-widgets"
WEATHER_CACHE_PATH = CACHE_DIR / "weather.json"
CURRENCY_CACHE_PATH = CACHE_DIR / "currency.json"
DISK_CACHE_PATH = CACHE_DIR / "disk.json"
UPDATES_CACHE_PATH = CACHE_DIR / "updates.json"
DEEPSEEK_STATE_PATH = Path.home() / ".cache" / "deepseek-usage" / "state.json"
BATTERY_HISTORY_PATH = CACHE_DIR / "battery-history.json"
CONTROL_SOCKET_PATH = CACHE_DIR / "control.sock"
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
    ("matrix", "Matrix Rain"),
    ("battery", "Battery"),
    ("youtube", "YouTube"),
    ("todo", "To Do"),
    ("clock", "Analog Clock"),
    ("network", "Network"),
    ("media", "Media"),
    ("pomodoro", "Pomodoro"),
    ("mixer", "System Mixer"),
    ("notes", "Notes"),
    ("touch", "Touchscreen"),
    ("sensors", "Thermal Sensors"),
    ("stopwatch", "Stopwatch"),
    ("updates", "System Updates"),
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

MATRIX_MIN_WIDTH = 220
MATRIX_MIN_HEIGHT = 140
MATRIX_MAX_WIDTH = 1600
MATRIX_MAX_HEIGHT = 1200
MATRIX_DEFAULT_WIDTH = 460
MATRIX_DEFAULT_HEIGHT = 300
MATRIX_FONT_FAMILY = "Noto Sans Mono CJK JP"
MATRIX_CHARSET = (
    "アイウエオカキクケコサシスセソタチツテトナニヌネノ"
    "ハヒフヘホマミムメモヤユヨラリルレロワヲン0123456789"
)
MATRIX_COLOR_OPTIONS = (
    ("theme", "Theme accent", "theme"),
    ("#39ff88", "Green", "green"),
    ("#34d9ff", "Cyan", "cyan"),
    ("#5f8bff", "Blue", "blue"),
    ("#b47cff", "Purple", "purple"),
    ("#ffd166", "Amber", "amber"),
    ("#ff5d73", "Red", "red"),
    ("#f2f7f2", "White", "white"),
)
MATRIX_COLOR_VALUES = {
    value for value, _name, _class_name in MATRIX_COLOR_OPTIONS
}
# (config key, label, minimum, maximum, slider step, displayed decimals, unit)
MATRIX_OPTION_DEFS = (
    ("matrix_speed", "Speed", 0.25, 3.0, 0.005, 3, "x"),
    ("matrix_density", "Droplets", 0.0, 10.0, 0.001, 3, "%"),
    ("matrix_opacity", "Opacity", 0.0, 10.0, 0.001, 3, "%"),
    ("matrix_fade", "Fade", 0.0, 10.0, 0.001, 3, "%"),
    ("matrix_randomness", "Randomness", 0.0, 1.0, 0.001, 3, "%"),
    ("matrix_widget_opacity", "Widget opacity", 0.1, 1.0, 0.001, 3, "%"),
    ("matrix_glyph_size", "Glyph size", 8.0, 22.0, 0.1, 1, "px"),
)
MATRIX_OPTION_MAP = {
    entry[0]: entry for entry in MATRIX_OPTION_DEFS
}
SNAP_GRID_MIN = 10
SNAP_GRID_MAX = 300
SNAP_GRID_DEFAULT = 40
CLOCK_MIN_SIZE = 160
CLOCK_MAX_SIZE = 400
CLOCK_DEFAULT_SIZE = 260
CLOCK_FONT_FAMILY = "JetBrainsMono Nerd Font Mono"
CLOCK_LOCAL_ZONE = "Asia/Tokyo"
CLOCK_LOCAL_TZ = None
if ZoneInfo is not None:
    try:
        CLOCK_LOCAL_TZ = ZoneInfo(CLOCK_LOCAL_ZONE)
    except Exception:
        CLOCK_LOCAL_TZ = None
CLOCK_TORONTO_ZONE = "America/Toronto"
CLOCK_TORONTO_TZ = None
if ZoneInfo is not None:
    try:
        CLOCK_TORONTO_TZ = ZoneInfo(CLOCK_TORONTO_ZONE)
    except Exception:
        CLOCK_TORONTO_TZ = None
CLOCK_ZONE_OPTIONS = (
    ("local", "Local"),
    ("toronto", "Toronto"),
    ("both", "Both"),
)
CLOCK_ZONE_VALUES = {
    value for value, _label in CLOCK_ZONE_OPTIONS
}
CLOCK_LAYOUT_OPTIONS = (
    ("horizontal", "Side by side"),
    ("vertical", "Stacked"),
)
CLOCK_LAYOUT_VALUES = {
    value for value, _label in CLOCK_LAYOUT_OPTIONS
}
CLOCK_LABEL_BAND = 22
CLOCK_DATE_BAND = 16
CLOCK_COLOR_OPTIONS = (
    ("theme", "Theme accent", "theme"),
    ("#f2f7f2", "White", "white"),
    ("#34d9ff", "Cyan", "cyan"),
    ("#39ff88", "Green", "green"),
    ("#ffd166", "Amber", "amber"),
    ("#ff8a5c", "Orange", "orange"),
    ("#b47cff", "Purple", "purple"),
    ("#ff5d73", "Red", "red"),
)
CLOCK_COLOR_VALUES = {
    value for value, _name, _class_name in CLOCK_COLOR_OPTIONS
}
CLOCK_NUMERAL_OPTIONS = (
    ("arabic", "Arabic"),
    ("roman", "Roman"),
    ("none", "None"),
)
CLOCK_NUMERAL_VALUES = {
    value for value, _label in CLOCK_NUMERAL_OPTIONS
}
CLOCK_BOOL_OPTIONS = (
    "clock_show_labels",
    "clock_show_date",
    "clock_face_fill",
    "clock_show_ticks",
    "clock_show_seconds",
    "clock_smooth_seconds",
)
# (config key, label, minimum, maximum, slider step, displayed decimals, unit)
CLOCK_OPTION_DEFS = (
    (
        "clock_size",
        "Size",
        float(CLOCK_MIN_SIZE),
        float(CLOCK_MAX_SIZE),
        1.0,
        0,
        "px",
    ),
    (
        "clock_widget_opacity",
        "Widget opacity",
        0.1,
        1.0,
        0.001,
        3,
        "%",
    ),
)
CLOCK_OPTION_MAP = {
    entry[0]: entry for entry in CLOCK_OPTION_DEFS
}

# (config value, button label, chart title label, seconds retained)
BATTERY_HISTORY_OPTIONS = (
    ("5m", "5M", "5 MIN", 300.0),
    ("10m", "10M", "10 MIN", 600.0),
    ("30m", "30M", "30 MIN", 1800.0),
    ("1h", "1H", "1 HOUR", 3600.0),
    ("12h", "12H", "12 HOURS", 43200.0),
)
BATTERY_HISTORY_VALUES = {entry[0] for entry in BATTERY_HISTORY_OPTIONS}
BATTERY_HISTORY_MAP = {entry[0]: entry for entry in BATTERY_HISTORY_OPTIONS}
BATTERY_HISTORY_DEFAULT = "5m"

CONTROL_BAR_POSITION_OPTIONS = (
    ("top", "Up"),
    ("bottom", "Down"),
    ("left", "Left"),
    ("right", "Right"),
    ("waybar", "Waybar"),
)
CONTROL_BAR_POSITION_VALUES = {
    value for value, _label in CONTROL_BAR_POSITION_OPTIONS
}
CONTROL_BAR_POSITION_DEFAULT = "bottom"
CONTROL_BAR_HEIGHT = 36

TODO_PRIORITY_OPTIONS = (
    ("none", "NONE"),
    ("low", "LOW"),
    ("medium", "MED"),
    ("high", "HIGH"),
)
TODO_PRIORITY_VALUES = {
    value for value, _label in TODO_PRIORITY_OPTIONS
}
TODO_PRIORITY_LABELS = dict(TODO_PRIORITY_OPTIONS)
TODO_PRIORITY_CYCLE = tuple(value for value, _label in TODO_PRIORITY_OPTIONS)

WIDGET_HAS_FOOTER = {
    "weather",
    "currency",
    "deepseek",
    "disk",
    "battery",
    "network",
    "media",
    "pomodoro",
    "mixer",
    "notes",
    "touch",
    "sensors",
    "stopwatch",
    "updates",
}
WIDGET_ACCENT_OPTIONS = CLOCK_COLOR_OPTIONS
WIDGET_ACCENT_VALUES = CLOCK_COLOR_VALUES
# (setting key, label, minimum, maximum, slider step, decimals, unit)
WIDGET_CUSTOM_NUMERIC_OPTIONS = (
    ("widget_scale", "Scale", 0.65, 1.8, 0.01, 2, "%"),
    ("widget_width_scale", "Width", 0.65, 2.4, 0.01, 2, "%"),
    ("widget_opacity", "Opacity", 0.1, 1.0, 0.01, 2, "%"),
    ("widget_font_scale", "Font scale", 0.70, 1.60, 0.01, 2, "%"),
    (
        "widget_bg_opacity",
        "Card background",
        0.0,
        1.5,
        0.01,
        2,
        "%",
    ),
    ("widget_padding", "Padding", 0.50, 2.00, 0.01, 2, "%"),
    ("widget_border_width", "Border width", 0.0, 4.0, 0.5, 1, " px"),
    ("widget_radius", "Corner radius", 0.0, 40.0, 1.0, 0, "px"),
)
WIDGET_CUSTOM_NUMERIC_MAP = {
    entry[0]: entry for entry in WIDGET_CUSTOM_NUMERIC_OPTIONS
}
WIDGET_CUSTOM_RADIUS_DEFAULTS = {
    key: 18.0 if key == "matrix" else 22.0
    for key, _label in WIDGET_OPTIONS
}
WIDGET_CUSTOM_MAP_DEFAULTS = {
    "widget_scale": {key: 1.0 for key, _label in WIDGET_OPTIONS},
    "widget_width_scale": {
        key: 1.0 for key, _label in WIDGET_OPTIONS
    },
    "widget_opacity": {key: 1.0 for key, _label in WIDGET_OPTIONS},
    "widget_font_scale": {
        key: 1.0 for key, _label in WIDGET_OPTIONS
    },
    "widget_bg_opacity": {key: 1.0 for key, _label in WIDGET_OPTIONS},
    "widget_padding": {key: 1.0 for key, _label in WIDGET_OPTIONS},
    "widget_border_width": {
        key: 1.0 for key, _label in WIDGET_OPTIONS
    },
    "widget_radius": dict(WIDGET_CUSTOM_RADIUS_DEFAULTS),
}
WIDGET_CUSTOM_BOOL_OPTIONS = (
    "widget_show_header",
    "widget_show_footer",
)
WIDGET_CUSTOM_BOOL_DEFAULTS = {
    option: {key: True for key, _label in WIDGET_OPTIONS}
    for option in WIDGET_CUSTOM_BOOL_OPTIONS
}
WIDGET_ACCENT_DEFAULTS = {
    key: "theme" for key, _label in WIDGET_OPTIONS
}
WIDGET_SPECIFIC_BOOL_OPTIONS = (
    "weather_show_details",
    "weather_show_tomorrow",
    "weather_show_sun",
    "status_show_details",
    "status_show_top_cpu",
    "status_show_top_memory",
    "currency_show_chart",
    "currency_show_ranges",
    "deepseek_show_details",
    "disk_show_pie",
    "disk_show_files",
    "calendar_show_controls",
    "calendar_show_priority",
    "battery_show_chart",
    "battery_show_details",
    "battery_chart_fill",
    "youtube_show_options",
    "youtube_show_destination",
    "todo_show_completed",
    "todo_show_priority",
    "todo_show_due",
    "todo_sort_priority",
    "network_show_graph",
    "network_show_wifi",
    "network_show_ip",
    "media_show_controls",
    "media_show_progress",
    "media_show_album",
    "pomodoro_show_progress",
    "pomodoro_auto_start",
    "mixer_show_microphone",
    "mixer_show_brightness",
    "notes_show_graph",
    "notes_show_sidebar",
    "notes_show_unresolved",
    "touch_show_status",
    "touch_show_device",
    "touch_show_hint",
    "sensors_show_gpu",
    "sensors_show_storage",
    "sensors_show_wifi",
    "sensors_show_fans",
    "sensors_show_details",
    "stopwatch_show_status",
    "stopwatch_show_laps",
    "stopwatch_show_milliseconds",
    "updates_show_packages",
    "updates_show_omarchy",
    "updates_show_versions",
)
WIDGET_SPECIFIC_BOOL_DEFAULTS = {
    key: True for key in WIDGET_SPECIFIC_BOOL_OPTIONS
}
WIDGET_SPECIFIC_CHOICE_OPTIONS = (
    (
        "battery_history_interval",
        BATTERY_HISTORY_DEFAULT,
    ),
)
# (config key, label, minimum, maximum, slider step, decimals, default, unit)
WIDGET_SPECIFIC_NUMERIC_OPTIONS = (
    ("apps_columns", "Columns", 2, 6, 1, 0, 3, ""),
    ("todo_visible_rows", "Visible rows", 2, 30, 1, 0, 8, " rows"),
    ("top_process_count", "Top process rows", 1, 10, 1, 0, 5, " rows"),
    ("deepseek_window_hours", "Usage window", 1, 168, 1, 0, 24, " h"),
    ("disk_top_files", "Largest files", 1, 15, 1, 0, 8, " files"),
    ("notes_graph_height", "Graph height", 80, 260, 5, 0, 150, " px"),
    ("stopwatch_max_laps", "Visible laps", 1, 8, 1, 0, 3, " laps"),
    ("updates_max_packages", "Visible packages", 1, 12, 1, 0, 5, " rows"),
    ("pomodoro_focus_minutes", "Focus minutes", 5, 120, 1, 0, 25, " min"),
    ("pomodoro_break_minutes", "Short break", 1, 60, 1, 0, 5, " min"),
    ("pomodoro_long_break_minutes", "Long break", 1, 90, 1, 0, 15, " min"),
    (
        "pomodoro_sessions_before_long_break",
        "Long break after",
        2,
        8,
        1,
        0,
        4,
        " sessions",
    ),
)
WIDGET_SPECIFIC_NUMERIC_MAP = {
    entry[0]: entry for entry in WIDGET_SPECIFIC_NUMERIC_OPTIONS
}
WIDGET_SPECIFIC_BOOL_LABELS = {
    "weather_show_details": "Show detailed lines",
    "weather_show_tomorrow": "Show tomorrow forecast",
    "weather_show_sun": "Show sunrise and sunset",
    "status_show_details": "Show metric details",
    "status_show_top_cpu": "Show top CPU list",
    "status_show_top_memory": "Show top memory list",
    "currency_show_chart": "Show chart",
    "currency_show_ranges": "Show range buttons",
    "deepseek_show_details": "Show metric details",
    "disk_show_pie": "Show usage pie",
    "disk_show_files": "Show biggest files",
    "calendar_show_controls": "Show navigation",
    "calendar_show_priority": "Show priority outlines",
    "battery_show_chart": "Show drain chart",
    "battery_show_details": "Show metric details",
    "battery_chart_fill": "Fill chart area",
    "youtube_show_options": "Show download options",
    "youtube_show_destination": "Show destination path",
    "todo_show_completed": "Show completed tasks",
    "todo_show_priority": "Show priority controls",
    "todo_show_due": "Show due date controls",
    "todo_sort_priority": "Sort by priority",
    "network_show_graph": "Show traffic graph",
    "network_show_wifi": "Show Wi-Fi details",
    "network_show_ip": "Show IP address",
    "media_show_controls": "Show playback controls",
    "media_show_progress": "Show track progress",
    "media_show_album": "Show album",
    "pomodoro_show_progress": "Show phase progress",
    "pomodoro_auto_start": "Auto-start next phase",
    "mixer_show_microphone": "Show microphone",
    "mixer_show_brightness": "Show brightness",
    "notes_show_graph": "Show link graph",
    "notes_show_sidebar": "Show note sidebar",
    "notes_show_unresolved": "Show unresolved links",
    "touch_show_status": "Show touch status",
    "touch_show_device": "Show device name",
    "touch_show_hint": "Show hint",
    "sensors_show_gpu": "Show GPU temperature",
    "sensors_show_storage": "Show storage temperature",
    "sensors_show_wifi": "Show Wi-Fi temperature",
    "sensors_show_fans": "Show fan speeds",
    "sensors_show_details": "Show sensor details",
    "stopwatch_show_status": "Show run status",
    "stopwatch_show_laps": "Show laps",
    "stopwatch_show_milliseconds": "Show centiseconds",
    "updates_show_packages": "Show package list",
    "updates_show_omarchy": "Show Omarchy update status",
    "updates_show_versions": "Show old and new versions",
}
WIDGET_SPECIFIC_CHOICE_LABELS = {
    "battery_history_interval": "History interval",
}
WIDGET_PICKER_LABELS = {
    "weather": "Weather",
    "status": "Status",
    "currency": "Currency",
    "deepseek": "DeepSeek",
    "disk": "Disk",
    "apps": "Apps",
    "calendar": "Calendar",
    "matrix": "Matrix",
    "battery": "Battery",
    "youtube": "YouTube",
    "todo": "To Do",
    "clock": "Clock",
    "network": "Network",
    "media": "Media",
    "pomodoro": "Pomodoro",
    "mixer": "Mixer",
    "notes": "Notes",
    "touch": "Touchscreen",
    "sensors": "Sensors",
    "stopwatch": "Stopwatch",
    "updates": "Updates",
}
WIDGET_SPECIFIC_BY_WIDGET = {
    "weather": (
        "weather_show_details",
        "weather_show_tomorrow",
        "weather_show_sun",
    ),
    "status": (
        "status_show_details",
        "status_show_top_cpu",
        "status_show_top_memory",
        "top_process_count",
    ),
    "currency": (
        "currency_show_chart",
        "currency_show_ranges",
    ),
    "deepseek": (
        "deepseek_show_details",
        "deepseek_window_hours",
    ),
    "disk": (
        "disk_show_pie",
        "disk_show_files",
        "disk_top_files",
    ),
    "apps": (
        "apps_columns",
    ),
    "calendar": (
        "calendar_show_controls",
        "calendar_show_priority",
    ),
    "matrix": (),
    "battery": (
        "battery_history_interval",
        "battery_show_chart",
        "battery_show_details",
        "battery_chart_fill",
    ),
    "youtube": (
        "youtube_show_options",
        "youtube_show_destination",
    ),
    "todo": (
        "todo_show_completed",
        "todo_show_priority",
        "todo_show_due",
        "todo_sort_priority",
        "todo_visible_rows",
    ),
    "clock": (),
    "network": (
        "network_show_graph",
        "network_show_wifi",
        "network_show_ip",
    ),
    "media": (
        "media_show_controls",
        "media_show_progress",
        "media_show_album",
    ),
    "pomodoro": (
        "pomodoro_show_progress",
        "pomodoro_auto_start",
        "pomodoro_focus_minutes",
        "pomodoro_break_minutes",
        "pomodoro_long_break_minutes",
        "pomodoro_sessions_before_long_break",
    ),
    "mixer": (
        "mixer_show_microphone",
        "mixer_show_brightness",
    ),
    "notes": (
        "notes_show_graph",
        "notes_show_sidebar",
        "notes_show_unresolved",
        "notes_graph_height",
    ),
    "touch": (
        "touch_show_status",
        "touch_show_device",
        "touch_show_hint",
    ),
    "sensors": (
        "sensors_show_gpu",
        "sensors_show_storage",
        "sensors_show_wifi",
        "sensors_show_fans",
        "sensors_show_details",
    ),
    "stopwatch": (
        "stopwatch_show_status",
        "stopwatch_show_laps",
        "stopwatch_show_milliseconds",
        "stopwatch_max_laps",
    ),
    "updates": (
        "updates_show_packages",
        "updates_show_omarchy",
        "updates_show_versions",
        "updates_max_packages",
    ),
}

DEFAULT_CONFIG = {
    "opacity": 0.97,
    "widget_visibility": {
        key: True for key, _label in WIDGET_OPTIONS
    },
    "bubbles_enabled": True,
    "snap_enabled": False,
    "snap_centers": False,
    "snap_grid_size": SNAP_GRID_DEFAULT,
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
    "matrix_width": MATRIX_DEFAULT_WIDTH,
    "matrix_height": MATRIX_DEFAULT_HEIGHT,
    "matrix_color": "theme",
    "matrix_speed": 1.0,
    "matrix_density": 0.65,
    "matrix_opacity": 0.90,
    "matrix_fade": 0.65,
    "matrix_randomness": 1.0,
    "matrix_widget_opacity": 1.0,
    "matrix_glyph_size": 13.0,
    "clock_size": CLOCK_DEFAULT_SIZE,
    "clock_color": "theme",
    "clock_zone_mode": "local",
    "clock_layout": "horizontal",
    "clock_numerals": "arabic",
    "clock_show_labels": True,
    "clock_show_date": False,
    "clock_face_fill": True,
    "clock_show_ticks": True,
    "clock_show_seconds": True,
    "clock_smooth_seconds": True,
    "clock_widget_opacity": 1.0,
    "widget_controls_position": CONTROL_BAR_POSITION_DEFAULT,
    "active_preset": "",
    "widget_scale": dict(WIDGET_CUSTOM_MAP_DEFAULTS["widget_scale"]),
    "widget_width_scale": dict(
        WIDGET_CUSTOM_MAP_DEFAULTS["widget_width_scale"]
    ),
    "widget_opacity": dict(
        WIDGET_CUSTOM_MAP_DEFAULTS["widget_opacity"]
    ),
    "widget_font_scale": dict(
        WIDGET_CUSTOM_MAP_DEFAULTS["widget_font_scale"]
    ),
    "widget_bg_opacity": dict(
        WIDGET_CUSTOM_MAP_DEFAULTS["widget_bg_opacity"]
    ),
    "widget_padding": dict(
        WIDGET_CUSTOM_MAP_DEFAULTS["widget_padding"]
    ),
    "widget_border_width": dict(
        WIDGET_CUSTOM_MAP_DEFAULTS["widget_border_width"]
    ),
    "widget_radius": dict(
        WIDGET_CUSTOM_MAP_DEFAULTS["widget_radius"]
    ),
    "widget_show_header": dict(
        WIDGET_CUSTOM_BOOL_DEFAULTS["widget_show_header"]
    ),
    "widget_show_footer": dict(
        WIDGET_CUSTOM_BOOL_DEFAULTS["widget_show_footer"]
    ),
    "widget_accent": dict(WIDGET_ACCENT_DEFAULTS),
    **WIDGET_SPECIFIC_BOOL_DEFAULTS,
    "battery_history_interval": BATTERY_HISTORY_DEFAULT,
    "apps_columns": 3,
    "todo_visible_rows": 8,
    "notes_graph_height": 150,
    "touch_enabled": True,
    "updates_refresh_seconds": 1800,
    "stopwatch_max_laps": 3,
    "updates_max_packages": 5,
    "pomodoro_focus_minutes": 25,
    "pomodoro_break_minutes": 5,
    "pomodoro_long_break_minutes": 15,
    "pomodoro_sessions_before_long_break": 4,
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
    ("bubble_spring", "Spring", 0.05, 1.0, 0.001, 3),
    ("bubble_damping", "Damping", 0.10, 2.0, 0.001, 3),
    ("bubble_wander", "Wander", 0.0, 60.0, 0.1, 2),
    ("bubble_swirl", "Swirl", 0.0, 0.06, 0.0001, 4),
    ("bubble_max_speed", "Max speed", 40.0, 400.0, 0.5, 1),
    ("bubble_bounce", "Bounce", 0.20, 1.0, 0.001, 3),
    ("bubble_rest_speed", "Rest speed", 1.0, 20.0, 0.05, 2),
    ("bubble_rest_delay", "Rest delay", 0.2, 5.0, 0.01, 2),
    ("opacity", "Opacity", 0.30, 1.0, 0.001, 3),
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
    config["snap_enabled"] = bool(config.get("snap_enabled", False))
    config["snap_centers"] = bool(config.get("snap_centers", False))
    try:
        snap_grid_size = int(
            round(float(config.get("snap_grid_size", SNAP_GRID_DEFAULT)))
        )
    except (TypeError, ValueError):
        snap_grid_size = SNAP_GRID_DEFAULT
    config["snap_grid_size"] = min(
        SNAP_GRID_MAX, max(SNAP_GRID_MIN, snap_grid_size)
    )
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

    for key, default, minimum, maximum in (
        ("matrix_width", MATRIX_DEFAULT_WIDTH, MATRIX_MIN_WIDTH, MATRIX_MAX_WIDTH),
        ("matrix_height", MATRIX_DEFAULT_HEIGHT, MATRIX_MIN_HEIGHT, MATRIX_MAX_HEIGHT),
    ):
        try:
            value = int(round(float(config.get(key, default))))
        except (TypeError, ValueError):
            value = default
        config[key] = min(maximum, max(minimum, value))

    for key, _label, lower, upper, _step, _digits, _unit in MATRIX_OPTION_DEFS:
        default = float(DEFAULT_CONFIG.get(key, lower))
        try:
            value = float(config.get(key, default))
        except (TypeError, ValueError):
            value = default
        config[key] = min(upper, max(lower, value))

    matrix_color = config.get("matrix_color", "theme")
    if matrix_color not in MATRIX_COLOR_VALUES:
        matrix_color = "theme"
    config["matrix_color"] = matrix_color

    for key, _label, lower, upper, _step, _digits, _unit in CLOCK_OPTION_DEFS:
        default = float(DEFAULT_CONFIG.get(key, lower))
        try:
            value = float(config.get(key, default))
        except (TypeError, ValueError):
            value = default
        value = min(upper, max(lower, value))
        if key == "clock_size":
            value = int(round(value))
        config[key] = value
    clock_color = config.get("clock_color", "theme")
    if clock_color not in CLOCK_COLOR_VALUES:
        clock_color = "theme"
    config["clock_color"] = clock_color
    clock_zone_mode = config.get("clock_zone_mode", "local")
    if clock_zone_mode not in CLOCK_ZONE_VALUES:
        clock_zone_mode = "local"
    config["clock_zone_mode"] = clock_zone_mode
    clock_layout = config.get("clock_layout", "horizontal")
    if clock_layout not in CLOCK_LAYOUT_VALUES:
        clock_layout = "horizontal"
    config["clock_layout"] = clock_layout
    clock_numerals = config.get("clock_numerals", "arabic")
    if clock_numerals not in CLOCK_NUMERAL_VALUES:
        clock_numerals = "arabic"
    config["clock_numerals"] = clock_numerals
    for key in CLOCK_BOOL_OPTIONS:
        config[key] = bool(config.get(key, bool(DEFAULT_CONFIG[key])))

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

    for (
        option_key,
        _label,
        lower,
        upper,
        _step,
        digits,
        _unit,
    ) in WIDGET_CUSTOM_NUMERIC_OPTIONS:
        default_map = DEFAULT_CONFIG[option_key]
        raw_map = config.get(option_key)
        normalized = {}
        for widget_key, _widget_label in WIDGET_OPTIONS:
            default = float(default_map[widget_key])
            value = (
                raw_map.get(widget_key, default)
                if isinstance(raw_map, dict)
                else default
            )
            try:
                numeric = float(value)
            except (TypeError, ValueError):
                numeric = default
            numeric = min(float(upper), max(float(lower), numeric))
            normalized[widget_key] = round(numeric, int(digits))
        config[option_key] = normalized

    for option_key in WIDGET_CUSTOM_BOOL_OPTIONS:
        default_map = WIDGET_CUSTOM_BOOL_DEFAULTS[option_key]
        raw_map = config.get(option_key)
        config[option_key] = {
            widget_key: bool(
                raw_map.get(widget_key, default_map[widget_key])
            )
            if isinstance(raw_map, dict)
            else bool(default_map[widget_key])
            for widget_key, _widget_label in WIDGET_OPTIONS
        }

    raw_accents = config.get("widget_accent")
    normalized_accents = {}
    for widget_key, _widget_label in WIDGET_OPTIONS:
        value = (
            raw_accents.get(widget_key, "theme")
            if isinstance(raw_accents, dict)
            else "theme"
        )
        if value not in WIDGET_ACCENT_VALUES:
            value = "theme"
        normalized_accents[widget_key] = value
    config["widget_accent"] = normalized_accents

    for option_key in WIDGET_SPECIFIC_BOOL_OPTIONS:
        config[option_key] = bool(config.get(option_key, True))

    for option_key, default in WIDGET_SPECIFIC_CHOICE_OPTIONS:
        value = config.get(option_key, default)
        if option_key == "battery_history_interval":
            valid_values = BATTERY_HISTORY_VALUES
            if value not in valid_values:
                value = default
        config[option_key] = value

    for (
        option_key,
        _label,
        lower,
        upper,
        _step,
        digits,
        default,
        _unit,
    ) in WIDGET_SPECIFIC_NUMERIC_OPTIONS:
        try:
            numeric = float(config.get(option_key, default))
        except (TypeError, ValueError):
            numeric = float(default)
        numeric = min(float(upper), max(float(lower), numeric))
        if int(digits) == 0:
            config[option_key] = int(round(numeric))
        else:
            config[option_key] = round(numeric, int(digits))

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
    control_position = config.get(
        "widget_controls_position", CONTROL_BAR_POSITION_DEFAULT
    )
    if control_position not in CONTROL_BAR_POSITION_VALUES:
        control_position = CONTROL_BAR_POSITION_DEFAULT
    config["widget_controls_position"] = control_position
    config["active_preset"] = str(config.get("active_preset") or "")
    config["touch_enabled"] = bool(config.get("touch_enabled", True))
    try:
        config["updates_refresh_seconds"] = max(
            300, int(config.get("updates_refresh_seconds", 1800))
        )
    except (TypeError, ValueError):
        config["updates_refresh_seconds"] = 1800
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


def _normalize_due_date(value):
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return datetime.date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def read_todos() -> list[dict]:
    try:
        if not TODO_PATH.exists():
            return []
        raw = json.loads(TODO_PATH.read_text())
        if isinstance(raw, dict):
            items = raw.get("items", [])
        elif isinstance(raw, list):
            items = raw
        else:
            items = []
        todos = []
        used_ids = set()
        for entry in items:
            if isinstance(entry, str):
                text = entry.strip()
                done = False
                item_id = None
                priority = "none"
                due = ""
            elif isinstance(entry, dict):
                text = str(entry.get("text", "")).strip()
                done = bool(entry.get("done", False))
                try:
                    item_id = int(entry.get("id"))
                except (TypeError, ValueError):
                    item_id = None
                priority = str(entry.get("priority") or "none").lower()
                if priority not in TODO_PRIORITY_VALUES:
                    priority = "none"
                normalized_due = _normalize_due_date(entry.get("due"))
                due = normalized_due if normalized_due is not None else ""
            else:
                continue
            if not text:
                continue
            if item_id is None or item_id <= 0 or item_id in used_ids:
                item_id = 1
                while item_id in used_ids:
                    item_id += 1
            used_ids.add(item_id)
            todos.append(
                {
                    "id": item_id,
                    "text": text[:200],
                    "done": done,
                    "priority": priority,
                    "due": due,
                }
            )
        return todos
    except Exception:
        LOGGER.exception("Could not read %s", TODO_PATH)
        return []


def write_todos(todos: list[dict]) -> bool:
    try:
        temporary = TODO_PATH.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(
                {"version": 2, "items": todos},
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        )
        os.replace(temporary, TODO_PATH)
        return True
    except Exception:
        LOGGER.exception("Could not save %s", TODO_PATH)
        return False


def _extract_note_links(body: str) -> list[str]:
    links = []
    seen = set()
    for match in re.finditer(r"\[\[([^\[\]\n]+?)\]\]", body or ""):
        target = match.group(1).split("|", 1)[0].split("#", 1)[0].strip()
        key = target.casefold()
        if not target or key in seen:
            continue
        seen.add(key)
        links.append(target)
    return links


def read_notes() -> list[dict]:
    try:
        if not NOTES_PATH.exists():
            return []
        raw = json.loads(NOTES_PATH.read_text())
        if isinstance(raw, dict):
            items = raw.get("notes", raw.get("items", []))
        elif isinstance(raw, list):
            items = raw
        else:
            items = []
        notes = []
        used_ids = set()
        for entry in items:
            if not isinstance(entry, dict):
                continue
            title = str(entry.get("title") or "Untitled").strip() or "Untitled"
            body = str(entry.get("body") or "")
            try:
                note_id = int(entry.get("id"))
            except (TypeError, ValueError):
                note_id = None
            if note_id is None or note_id <= 0 or note_id in used_ids:
                note_id = 1
                while note_id in used_ids:
                    note_id += 1
            used_ids.add(note_id)
            try:
                created = float(entry.get("created") or time.time())
            except (TypeError, ValueError):
                created = time.time()
            try:
                updated = float(entry.get("updated") or created)
            except (TypeError, ValueError):
                updated = created
            notes.append(
                {
                    "id": note_id,
                    "title": title[:200],
                    "body": body[:20000],
                    "created": created,
                    "updated": updated,
                }
            )
        return notes
    except Exception:
        LOGGER.exception("Could not read %s", NOTES_PATH)
        return []


def write_notes(notes: list[dict]) -> bool:
    try:
        temporary = NOTES_PATH.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(
                {"version": 1, "notes": notes},
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        )
        os.replace(temporary, NOTES_PATH)
        return True
    except Exception:
        LOGGER.exception("Could not save %s", NOTES_PATH)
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
            "precipitation_probability_max,sunrise,sunset"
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
    codes = daily.get("weather_code") or []
    highs = daily.get("temperature_2m_max") or []
    lows = daily.get("temperature_2m_min") or []
    sunrises = daily.get("sunrise") or []
    sunsets = daily.get("sunset") or []
    high = highs[0] if highs else None
    low = lows[0] if lows else None
    tomorrow_code = (
        int(codes[1])
        if len(codes) > 1 and codes[1] is not None
        else None
    )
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
        "sunrise": sunrises[0] if sunrises else None,
        "sunset": sunsets[0] if sunsets else None,
        "tomorrow_high": highs[1] if len(highs) > 1 else None,
        "tomorrow_low": lows[1] if len(lows) > 1 else None,
        "tomorrow_rain": (
            rain[1] if len(rain) > 1 and rain[1] is not None else None
        ),
        "tomorrow_desc": (
            WMO_DESCRIPTIONS.get(
                tomorrow_code, f"Weather code {tomorrow_code}"
            )
            if tomorrow_code is not None
            else None
        ),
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
    HISTORY_SECONDS = 43200.0
    HISTORY_SAVE_INTERVAL = 60.0

    def __init__(self, on_update):
        self.on_update = on_update
        self.history = []
        self.last_history_save = 0.0
        self.battery_devices = []
        self.ac_devices = []
        self.data = {"ok": False, "loading": True}
        self._discover()
        self._load_history()
        self.sample()

    def _load_history(self):
        try:
            raw = json.loads(BATTERY_HISTORY_PATH.read_text())
        except (OSError, ValueError):
            return
        if not isinstance(raw, list):
            return
        now = time.time()
        loaded = []
        for entry in raw:
            if not isinstance(entry, (list, tuple)) or len(entry) < 2:
                continue
            try:
                stamp = float(entry[0])
                power = float(entry[1])
            except (TypeError, ValueError):
                continue
            if now - stamp <= self.HISTORY_SECONDS:
                loaded.append((stamp, power))
        self.history = sorted(loaded)[-21600:]

    def _save_history(self, now, force=False):
        if not force and now - self.last_history_save < self.HISTORY_SAVE_INTERVAL:
            return
        self.last_history_save = now
        try:
            temporary = BATTERY_HISTORY_PATH.with_suffix(".tmp")
            temporary.write_text(
                json.dumps(self.history, separators=(",", ":"))
            )
            os.replace(temporary, BATTERY_HISTORY_PATH)
        except Exception:
            LOGGER.exception("Could not save battery drain history")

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
        self._save_history(now)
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
.matrix-card {{
    background-color: {_rgba("#050b08", 0.88 * opacity)};
    border: 1px solid {_rgba(accent, 0.35 * opacity)};
    border-radius: 18px;
    padding: 10px 14px;
}}
.matrix-resize-handle,
.card-resize-handle {{
    background-color: transparent;
    background-image: none;
    border: 1px solid transparent;
    border-radius: 8px;
    box-shadow: none;
    text-shadow: none;
    min-height: 0;
    min-width: 0;
    margin: 0;
    padding: 0;
}}
.matrix-resize-handle:hover,
.card-resize-handle:hover {{
    background-color: {_rgba(accent, 0.10 * opacity)};
    border-color: {_rgba(accent, 0.35 * opacity)};
}}
.matrix-swatch {{
    background-image: none;
    border: 2px solid {_rgba(foreground, 0.20 * opacity)};
    border-radius: 12px;
    box-shadow: none;
    min-height: 0;
    min-width: 0;
    margin: 0;
    padding: 0;
}}
.matrix-swatch.theme {{ background-color: {accent}; }}
.matrix-swatch.green {{ background-color: #39ff88; }}
.matrix-swatch.cyan {{ background-color: #34d9ff; }}
.matrix-swatch.blue {{ background-color: #5f8bff; }}
.matrix-swatch.purple {{ background-color: #b47cff; }}
.matrix-swatch.amber {{ background-color: #ffd166; }}
.matrix-swatch.red {{ background-color: #ff5d73; }}
.matrix-swatch.white {{ background-color: #f2f7f2; }}
.matrix-swatch:hover {{
    border-color: {_rgba(foreground, 0.70 * opacity)};
}}
.matrix-swatch.active {{
    border-color: {_rgba(foreground, 0.98 * opacity)};
}}
.matrix-popover.background,
.matrix-popover.background > contents {{
    background-color: transparent;
    border: none;
    box-shadow: none;
    padding: 0;
}}
.matrix-popover.background > arrow {{
    background-color: transparent;
    border: none;
}}
.matrix-menu {{
    background-color: {_rgba(background, 0.96 * opacity)};
    border: 1px solid {_rgba(foreground, 0.22 * opacity)};
    border-radius: 14px;
    padding: 12px 14px;
}}
.clock-swatch {{
    background-image: none;
    border: 2px solid {_rgba(foreground, 0.20 * opacity)};
    border-radius: 12px;
    box-shadow: none;
    min-height: 0;
    min-width: 0;
    margin: 0;
    padding: 0;
}}
.clock-swatch.theme {{ background-color: {accent}; }}
.clock-swatch.green {{ background-color: #39ff88; }}
.clock-swatch.cyan {{ background-color: #34d9ff; }}
.clock-swatch.purple {{ background-color: #b47cff; }}
.clock-swatch.amber {{ background-color: #ffd166; }}
.clock-swatch.orange {{ background-color: #ff8a5c; }}
.clock-swatch.red {{ background-color: #ff5d73; }}
.clock-swatch.white {{ background-color: #f2f7f2; }}
.clock-swatch:hover {{
    border-color: {_rgba(foreground, 0.70 * opacity)};
}}
.clock-swatch.active {{
    border-color: {_rgba(foreground, 0.98 * opacity)};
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
.todo-add-entry {{
    background-color: {_rgba(background, 0.55 * opacity)};
    background-image: none;
    border: 1px solid {_rgba(foreground, 0.25 * opacity)};
    border-radius: 6px;
    box-shadow: none;
    color: {_rgba(foreground, 0.92 * opacity)};
    caret-color: {_rgba(accent, 0.95 * opacity)};
    font-size: 12px;
    min-height: 0;
    padding: 4px 8px;
}}
.todo-add-entry:focus {{
    border-color: {_rgba(accent, 0.65 * opacity)};
}}
.todo-entry {{
    background-color: transparent;
    background-image: none;
    border: 1px solid transparent;
    border-radius: 5px;
    box-shadow: none;
    color: {_rgba(foreground, 0.90 * opacity)};
    caret-color: {_rgba(accent, 0.95 * opacity)};
    font-size: 12px;
    min-height: 0;
    padding: 3px 6px;
}}
.todo-entry:focus {{
    background-color: {_rgba(accent, 0.08 * opacity)};
    border-color: {_rgba(accent, 0.55 * opacity)};
}}
.todo-entry.done {{
    color: {_rgba(foreground, 0.42 * opacity)};
}}
.todo-date-entry {{
    color: {_rgba(foreground, 0.72 * opacity)};
    font-size: 11px;
    padding: 3px 4px;
}}
.todo-date-entry.invalid {{
    border-color: {_rgba(color1, 0.72 * opacity)};
    color: {_rgba(color1, 0.95 * opacity)};
}}
.todo-priority-high {{
    color: {_rgba(color1, 0.98 * opacity)};
    border-color: {_rgba(color1, 0.62 * opacity)};
}}
.todo-priority-medium {{
    color: {_rgba(color3, 0.98 * opacity)};
    border-color: {_rgba(color3, 0.58 * opacity)};
}}
.todo-priority-low {{
    color: {_rgba(color2, 0.96 * opacity)};
    border-color: {_rgba(color2, 0.50 * opacity)};
}}
.todo-priority-none {{
    color: {_rgba(foreground, 0.55 * opacity)};
}}
.todo-scroll,
.todo-scroll viewport {{
    background-color: transparent;
    border: none;
}}
.todo-check {{
    min-height: 0;
    min-width: 0;
    margin: 0;
    padding: 2px;
}}
.todo-delete:hover {{
    color: {_rgba(color1, 0.95 * opacity)};
    border-color: {_rgba(color1, 0.55 * opacity)};
    background-color: {_rgba(color1, 0.12 * opacity)};
}}
.notes-sidebar {{
    background-color: {_rgba(background, 0.42 * opacity)};
    border: 1px solid {_rgba(foreground, 0.14 * opacity)};
    border-radius: 10px;
    padding: 6px;
}}
.notes-search,
.notes-title-entry {{
    background-color: {_rgba(background, 0.55 * opacity)};
    background-image: none;
    border: 1px solid {_rgba(foreground, 0.22 * opacity)};
    border-radius: 6px;
    box-shadow: none;
    color: {_rgba(foreground, 0.92 * opacity)};
    caret-color: {_rgba(accent, 0.95 * opacity)};
    min-height: 0;
    padding: 4px 7px;
}}
.notes-search {{
    font-size: 11px;
}}
.notes-title-entry {{
    font-size: 16px;
    font-weight: bold;
}}
.notes-search:focus,
.notes-title-entry:focus {{
    border-color: {_rgba(accent, 0.65 * opacity)};
}}
.notes-row {{
    background-color: transparent;
    background-image: none;
    border: 1px solid transparent;
    border-radius: 6px;
    box-shadow: none;
    text-shadow: none;
    color: {_rgba(foreground, 0.78 * opacity)};
    min-height: 0;
    min-width: 0;
    margin: 0;
    padding: 4px 6px;
}}
.notes-row:hover {{
    border-color: {_rgba(foreground, 0.30 * opacity)};
    background-color: {_rgba(foreground, 0.07 * opacity)};
}}
.notes-row.active {{
    border-color: {_rgba(accent, 0.58 * opacity)};
    background-color: {_rgba(accent, 0.15 * opacity)};
}}
.notes-row-title {{
    color: {_rgba(foreground, 0.82 * opacity)};
    font-size: 12px;
}}
.notes-row.active .notes-row-title {{
    color: {_rgba(accent, 0.98 * opacity)};
    font-weight: bold;
}}
.notes-list-scroll,
.notes-list-scroll viewport,
.notes-body-scroll,
.notes-body-scroll viewport {{
    background-color: transparent;
    border: none;
}}
.notes-textview {{
    background-color: transparent;
    color: {_rgba(foreground, 0.90 * opacity)};
    caret-color: {_rgba(accent, 0.95 * opacity)};
    font-size: 13px;
}}
.notes-textview text {{
    background-color: transparent;
    color: {_rgba(foreground, 0.90 * opacity)};
}}
.notes-textview text selection {{
    background-color: {_rgba(accent, 0.34 * opacity)};
    color: {_rgba(foreground, 0.98 * opacity)};
}}
.touch-state {{
    color: {_rgba(accent, 0.98 * opacity)};
    font-size: 24px;
    font-weight: bold;
}}
.touch-state.off {{
    color: {_rgba(color1, 0.98 * opacity)};
}}
.touch-device {{
    color: {_rgba(foreground, 0.68 * opacity)};
    font-size: 11px;
}}
.touch-toggle {{
    background-color: transparent;
    background-image: none;
    border: 1px solid {_rgba(accent, 0.52 * opacity)};
    border-radius: 8px;
    box-shadow: none;
    text-shadow: none;
    color: {_rgba(accent, 0.96 * opacity)};
    font-size: 12px;
    font-weight: bold;
    min-height: 0;
    padding: 6px 10px;
}}
.touch-toggle:hover {{
    background-color: {_rgba(accent, 0.12 * opacity)};
}}
.touch-toggle.off {{
    border-color: {_rgba(color1, 0.52 * opacity)};
    color: {_rgba(color1, 0.96 * opacity)};
}}
.touch-toggle.off:hover {{
    background-color: {_rgba(color1, 0.12 * opacity)};
}}
.stopwatch-time {{
    color: {_rgba(accent, 0.98 * opacity)};
    font-size: 42px;
    font-weight: bold;
}}
.stopwatch-status {{
    color: {_rgba(foreground, 0.68 * opacity)};
    font-size: 12px;
    font-weight: bold;
}}
.stopwatch-laps {{
    color: {_rgba(foreground, 0.62 * opacity)};
    font-size: 11px;
}}
.updates-count {{
    color: {_rgba(accent, 0.98 * opacity)};
    font-size: 36px;
    font-weight: bold;
}}
.updates-status {{
    color: {_rgba(foreground, 0.80 * opacity)};
    font-size: 14px;
}}
.updates-list {{
    color: {_rgba(foreground, 0.62 * opacity)};
    font-size: 11px;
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
.cal-day-high-a {{
    box-shadow: inset 0 0 0 1px {_rgba(color1, 0.96 * opacity)};
    font-weight: bold;
}}
.cal-day-high-b {{
    box-shadow: inset 0 0 0 1px {_rgba(color3, 0.96 * opacity)};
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
.net-label {{
    color: {_rgba(accent, 0.78 * opacity)};
    font-size: 11px;
    font-weight: bold;
}}
.net-rate {{
    color: {_rgba(foreground, 0.98 * opacity)};
    font-size: 25px;
    font-weight: bold;
}}
.net-rate-up {{
    color: {_rgba(color2, 0.98 * opacity)};
}}
.net-interface {{
    color: {_rgba(foreground, 0.70 * opacity)};
    font-size: 12px;
}}
.media-title {{
    color: {_rgba(foreground, 0.98 * opacity)};
    font-size: 18px;
    font-weight: bold;
}}
.media-artist {{
    color: {_rgba(accent, 0.95 * opacity)};
    font-size: 15px;
}}
.media-album {{
    color: {_rgba(foreground, 0.60 * opacity)};
    font-size: 12px;
}}
.media-status {{
    color: {_rgba(foreground, 0.70 * opacity)};
    font-size: 11px;
}}
.media-progress trough,
.pomodoro-progress trough,
.mixer-progress trough {{
    background-color: {_rgba(foreground, 0.16 * opacity)};
    border: none;
    border-radius: 3px;
    min-height: 6px;
}}
.media-progress progress,
.pomodoro-progress progress,
.mixer-progress progress {{
    background-color: {_rgba(accent, 0.82 * opacity)};
    border: none;
    border-radius: 3px;
    min-height: 6px;
}}
.pomodoro-time {{
    color: {_rgba(accent, 0.98 * opacity)};
    font-size: 42px;
    font-weight: bold;
}}
.pomodoro-phase {{
    color: {_rgba(accent, 0.82 * opacity)};
    font-size: 12px;
    font-weight: bold;
}}
.mixer-label {{
    color: {_rgba(foreground, 0.82 * opacity)};
    font-size: 12px;
}}
.mixer-value {{
    color: {_rgba(accent, 0.96 * opacity)};
    font-size: 14px;
    font-weight: bold;
}}
"""


WIDGET_FONT_BASE_SIZES = {
    "title": 12.0,
    "place": 18.0,
    "cond": 17.0,
    "detail": 14.0,
    "footer": 11.0,
    "key": 14.0,
    "value": 15.0,
    "metric-detail": 14.0,
    "topheading": 12.0,
    "toplist": 14.0,
    "pair-usd-cad": 15.0,
    "pair-usd-jpy": 15.0,
    "pair-cad-jpy": 15.0,
    "battery-percent": 30.0,
    "battery-status": 14.0,
    "cal-month": 13.0,
    "cal-weekday": 10.0,
    "cal-day": 12.0,
    "cal-nav": 11.0,
    "app-btn": 11.0,
    "yt-btn": 11.0,
    "yt-entry": 11.0,
    "todo-add-entry": 12.0,
    "todo-entry": 12.0,
    "option-label": 12.0,
    "range-btn": 11.0,
    "net-label": 11.0,
    "net-rate": 25.0,
    "net-interface": 12.0,
    "media-title": 18.0,
    "media-artist": 15.0,
    "media-album": 12.0,
    "media-status": 11.0,
    "pomodoro-time": 42.0,
    "pomodoro-phase": 12.0,
    "mixer-label": 12.0,
    "mixer-value": 14.0,
    "notes-search": 11.0,
    "notes-title-entry": 16.0,
    "notes-row-title": 12.0,
    "notes-textview": 13.0,
    "touch-state": 24.0,
    "touch-device": 11.0,
    "touch-toggle": 12.0,
    "stopwatch-time": 42.0,
    "stopwatch-status": 12.0,
    "stopwatch-laps": 11.0,
    "updates-count": 36.0,
    "updates-status": 14.0,
    "updates-list": 11.0,
}
WIDGET_ACCENT_TEXT_CLASSES = (
    "title",
    "key",
    "topheading",
    "pair-usd-cad",
    "cal-month",
    "battery-percent",
    "net-label",
    "media-artist",
    "pomodoro-time",
    "pomodoro-phase",
    "mixer-value",
    "stopwatch-time",
    "stopwatch-status",
    "updates-count",
    "updates-status",
)


def resolve_widget_accent(colors: dict, config: dict, key: str) -> str:
    accents = config.get("widget_accent")
    value = (
        accents.get(key, "theme")
        if isinstance(accents, dict)
        else "theme"
    )
    if value not in WIDGET_ACCENT_VALUES or value == "theme":
        return colors.get("accent", "#7daea3")
    return value


def build_widget_custom_css(
    colors: dict, opacity: float, config: dict
) -> str:
    foreground = colors.get("foreground", "#d4be98")
    background = colors.get("background", "#282828")
    theme_accent = colors.get("accent", "#7daea3")
    blocks = []
    for widget_key, _widget_label in WIDGET_OPTIONS:
        scale = float(
            config.get("widget_scale", {}).get(widget_key, 1.0)
        )
        font_scale = float(
            config.get("widget_font_scale", {}).get(widget_key, 1.0)
        )
        padding_scale = float(
            config.get("widget_padding", {}).get(widget_key, 1.0)
        )
        border_width = float(
            config.get("widget_border_width", {}).get(widget_key, 1.0)
        )
        radius = float(
            config.get("widget_radius", {}).get(widget_key, 22.0)
        )
        background_factor = float(
            config.get("widget_bg_opacity", {}).get(widget_key, 1.0)
        )
        accent = resolve_widget_accent(colors, config, widget_key)
        if widget_key == "matrix":
            root_selector = ".matrix-card.widget-matrix"
            root_background = _rgba(
                "#050b08",
                0.88 * opacity * background_factor,
            )
            root_border = _rgba(accent, 0.35 * opacity)
            vertical = 10.0 * scale * padding_scale
            horizontal = 14.0 * scale * padding_scale
        elif widget_key == "clock":
            root_selector = ".card.widget-clock"
            root_background = _rgba(
                background,
                0.55 * opacity * background_factor,
            )
            root_border = _rgba(foreground, 0.18 * opacity)
            vertical = 18.0 * scale * padding_scale
            horizontal = 24.0 * scale * padding_scale
        else:
            root_selector = f".card.widget-{widget_key}"
            root_background = _rgba(
                background,
                0.55 * opacity * background_factor,
            )
            root_border = _rgba(accent, 0.26 * opacity)
            vertical = 18.0 * scale * padding_scale
            horizontal = 24.0 * scale * padding_scale
        blocks.append(
            f"{root_selector} {{\n"
            f"    background-color: {root_background};\n"
            f"    border-radius: {radius:.1f}px;\n"
            f"    border-color: {root_border};\n"
            f"    border-width: {border_width:.2f}px;\n"
            f"    padding: {vertical:.2f}px {horizontal:.2f}px;\n"
            "}"
        )
        if scale != 1.0 or font_scale != 1.0:
            for css_class, base_size in WIDGET_FONT_BASE_SIZES.items():
                blocks.append(
                    f".widget-{widget_key} .{css_class} {{\n"
                    f"    font-size: {base_size * scale * font_scale:.2f}px;\n"
                    "}"
                )
        if widget_key not in ("matrix", "clock") and (
            accent != theme_accent or opacity != 1.0
        ):
            accent_color = _rgba(accent, 0.95 * opacity)
            selectors = ", ".join(
                f".widget-{widget_key} .{css_class}"
                for css_class in WIDGET_ACCENT_TEXT_CLASSES
            )
            blocks.append(f"{selectors} {{\n    color: {accent_color};\n}}")
            blocks.append(
                f".widget-{widget_key} .cal-day-today {{\n"
                f"    background-color: {_rgba(accent, 0.88 * opacity)};\n"
                "}"
            )
            blocks.append(
                f".widget-{widget_key} .range-btn.active {{\n"
                f"    color: {_rgba(accent, 0.98 * opacity)};\n"
                f"    border-color: {_rgba(accent, 0.62 * opacity)};\n"
                f"    background-color: {_rgba(accent, 0.15 * opacity)};\n"
                "}"
            )
    return "\n".join(blocks)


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


def make_gear_button(on_click, tooltip: str) -> Gtk.Button:
    button = Gtk.Button()
    button.set_relief(Gtk.ReliefStyle.NONE)
    button.set_can_focus(False)
    button.set_focus_on_click(False)
    button.set_tooltip_text(tooltip)
    button.get_style_context().add_class("update-btn")
    button.add(
        Gtk.Image.new_from_icon_name(
            "emblem-system-symbolic", Gtk.IconSize.BUTTON
        )
    )
    button.connect("clicked", lambda clicked: on_click(clicked))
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


MENU_EDGE_MARGIN = 12
MENU_ANCHOR_GAP = 8


def gear_anchor_rect(button, window, origin_x, origin_y):
    if button is None or window is None:
        return None
    try:
        translated = button.translate_coordinates(window, 0, 0)
        if len(translated) == 3:
            ok, x, y = translated
            if not ok:
                return None
        else:
            x, y = translated
        width = max(1, button.get_allocated_width())
        height = max(1, button.get_allocated_height())
        return (
            float(origin_x) + float(x),
            float(origin_y) + float(y),
            float(width),
            float(height),
        )
    except Exception:
        return None


def card_gear_anchor(card, button=None):
    owner = getattr(card, "_bubble_owner", None)
    if owner is None or button is None:
        return None
    _field, bubble = owner
    origin_x = float(int(round(float(bubble["x"]))))
    origin_y = float(int(round(float(bubble["y"]))))
    return gear_anchor_rect(button, card.window, origin_x, origin_y)


def popup_menu_position(monitor, anchor, width, height):
    geometry = monitor.get_geometry()
    screen_width = float(geometry.width)
    screen_height = float(geometry.height)
    anchor_x, anchor_y, anchor_width, anchor_height = anchor
    x = anchor_x + anchor_width / 2.0 - width / 2.0
    below = anchor_y + anchor_height + MENU_ANCHOR_GAP
    above = anchor_y - MENU_ANCHOR_GAP - height
    if below + height <= screen_height - MENU_EDGE_MARGIN:
        y = below
    elif above >= MENU_EDGE_MARGIN:
        y = above
    else:
        below_room = screen_height - MENU_EDGE_MARGIN - below
        above_room = anchor_y - MENU_ANCHOR_GAP - MENU_EDGE_MARGIN
        y = above if above_room >= below_room else below
    max_x = max(MENU_EDGE_MARGIN, screen_width - MENU_EDGE_MARGIN - width)
    max_y = max(MENU_EDGE_MARGIN, screen_height - MENU_EDGE_MARGIN - height)
    x = min(max(x, MENU_EDGE_MARGIN), max_x)
    y = min(max(y, MENU_EDGE_MARGIN), max_y)
    return int(round(x)), int(round(y))


class CardCustomizationMixin:
    def bind_card_frame(self, key, frame, base_width=None):
        self.widget_key = key
        self.card_frame = frame
        self.card_base_width = (
            float(base_width) if base_width is not None else 0.0
        )
        self.resizing = False
        self._card_resize_start_width_scale = 1.0
        self._card_resize_start_scale = 1.0
        self._card_resize_start_height = 1.0
        self._card_resize_start_pointer = (0.0, 0.0)
        self._card_geometry_timer_id = None
        frame.get_style_context().add_class(f"widget-{key}")

    def _widget_map_value(self, option_key, default):
        values = self.app.config.get(option_key)
        if isinstance(values, dict):
            value = values.get(self.widget_key, default)
        else:
            value = default
        try:
            return float(value)
        except (TypeError, ValueError):
            return float(default)

    def _widget_map_bool(self, option_key):
        values = self.app.config.get(option_key)
        if isinstance(values, dict):
            return bool(values.get(self.widget_key, True))
        return True

    def _apply_shared_visibility(self):
        header = getattr(self, "header", None)
        if header is not None:
            header.set_visible(self._widget_map_bool("widget_show_header"))
        footer = getattr(self, "footer", None)
        if footer is not None:
            footer.set_visible(self._widget_map_bool("widget_show_footer"))

    def _schedule_card_geometry_refresh(self):
        if self._card_geometry_timer_id is not None:
            return
        if not hasattr(self, "_bubble_owner"):
            return
        self._card_geometry_timer_id = GLib.timeout_add(
            80, self._refresh_card_geometry
        )

    def _refresh_card_geometry(self):
        self._card_geometry_timer_id = None
        try:
            self.app.refresh_bubble_geometry()
        except Exception:
            LOGGER.exception("Could not refresh widget geometry")
        return False

    def apply_card_customization(self):
        if self.card_base_width <= 0.0:
            return
        scale = self._widget_map_value("widget_scale", 1.0)
        width_scale = self._widget_map_value(
            "widget_width_scale", 1.0
        )
        width = max(
            160,
            int(
                round(
                    self.card_base_width * scale * width_scale
                )
            ),
        )
        self.window.set_size_request(width, -1)
        self.window.queue_resize()
        opacity = self._widget_map_value("widget_opacity", 1.0)
        try:
            self.card_frame.set_opacity(opacity)
        except Exception:
            LOGGER.exception("Could not apply widget opacity")
        self._apply_shared_visibility()
        apply_options = getattr(self, "apply_widget_options", None)
        if callable(apply_options):
            apply_options(width, scale)
        self._schedule_card_geometry_refresh()

    def setup_card_shell(self, key, frame, base_width):
        self.bind_card_frame(key, frame, base_width)
        self.card_overlay = Gtk.Overlay()
        self.card_overlay.add(frame)
        self.resize_handle = Gtk.Button()
        self.resize_handle.set_relief(Gtk.ReliefStyle.NONE)
        self.resize_handle.set_can_focus(False)
        self.resize_handle.set_focus_on_click(False)
        self.resize_handle.set_size_request(30, 30)
        self.resize_handle.set_halign(Gtk.Align.END)
        self.resize_handle.set_valign(Gtk.Align.END)
        self.resize_handle.set_tooltip_text("Drag to resize")
        self.resize_handle.get_style_context().add_class(
            "card-resize-handle"
        )
        self.resize_handle.connect(
            "pressed", self._on_card_resize_pressed
        )
        self.resize_handle.connect(
            "button-release-event", self._on_card_resize_release_event
        )
        self.card_overlay.add_overlay(self.resize_handle)
        self.window.add(self.card_overlay)
        self.window.show_all()
        self.apply_card_customization()
        GLib.timeout_add(120, self._apply_card_resize_cursor)

    def _on_card_settings_clicked(self, button=None):
        self.app.toggle_widget_custom_panel(
            self.widget_key, self.monitor, anchor_button=button
        )

    def _apply_card_resize_cursor(self):
        try:
            cursor = Gdk.Cursor.new_from_name(
                self.resize_handle.get_display(), "nwse-resize"
            )
            self.resize_handle.get_window().set_cursor(cursor)
        except Exception:
            pass
        return False

    def _on_card_resize_pressed(self, _button):
        owner = getattr(self, "_bubble_owner", None)
        if owner is None:
            return
        field, bubble = owner
        if bubble.get("dragging") or bubble.get("resizing"):
            return
        cursor = hyprland_cursor_pos()
        if cursor is None:
            return
        self.resizing = True
        self._card_resize_start_scale = self._widget_map_value(
            "widget_scale", 1.0
        )
        self._card_resize_start_width_scale = self._widget_map_value(
            "widget_width_scale", 1.0
        )
        self._card_resize_start_height = max(
            1.0, float(self.window.get_allocated_height())
        )
        self._card_resize_start_pointer = (
            float(cursor[0]),
            float(cursor[1]),
        )
        bubble["resizing"] = True
        bubble["vx"] = 0.0
        bubble["vy"] = 0.0
        field._start_button_monitor()
        field.wake()
        self.app.ensure_animation()
        LOGGER.info(
            "Widget resize started %s %.2fx %.2fx at %s",
            self.widget_key,
            self._card_resize_start_scale,
            self._card_resize_start_width_scale,
            self._card_resize_start_pointer,
        )

    def _on_card_resize_release_event(self, _button, event):
        if event.button != 1:
            return False
        owner = getattr(self, "_bubble_owner", None)
        if owner is None:
            return False
        field, bubble = owner
        if field.button_devices:
            return False
        if bubble.get("resizing"):
            field._finish_resize(bubble)
            field.wake()
            self.app.ensure_animation()
        return False

    def resize_motion(self, pointer_x, pointer_y):
        if not self.resizing:
            return
        start_x, start_y = self._card_resize_start_pointer
        dx = float(pointer_x) - start_x
        dy = float(pointer_y) - start_y
        start_scale = self._card_resize_start_scale
        start_width_scale = self._card_resize_start_width_scale
        start_height = max(1.0, self._card_resize_start_height)
        scale = start_scale + (dy / start_height) * start_scale
        width_scale = (
            start_width_scale
            + dx / max(1.0, self.card_base_width * start_scale)
        )
        scale_def = WIDGET_CUSTOM_NUMERIC_MAP["widget_scale"]
        width_def = WIDGET_CUSTOM_NUMERIC_MAP["widget_width_scale"]
        scale = min(
            float(scale_def[3]),
            max(float(scale_def[2]), scale),
        )
        width_scale = min(
            float(width_def[3]),
            max(float(width_def[2]), width_scale),
        )
        self.app.set_widget_resize(
            self.widget_key, scale, width_scale, persist=False
        )

    def finish_resize(self):
        if not self.resizing:
            return
        self.resizing = False
        self.app._save_config_now()
        self.app.refresh_bubble_geometry()
        LOGGER.info(
            "Widget resize finished %s %.2fx %.2fx",
            self.widget_key,
            self._widget_map_value("widget_scale", 1.0),
            self._widget_map_value("widget_width_scale", 1.0),
        )


class WeatherCard(CardCustomizationMixin):
    def __init__(self, app, monitor, labels: list[str]):
        self.app = app
        self.monitor = monitor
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
        self.header = header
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
        header.pack_end(
            make_gear_button(
                self._on_card_settings_clicked,
                "Weather settings",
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
            tomorrow_label = make_label("", "detail")
            sun_label = make_label("", "detail")
            for widget in (
                place,
                condition,
                detail_one,
                detail_two,
                tomorrow_label,
                sun_label,
            ):
                row.pack_start(widget, False, False, 0)
            rows_box.pack_start(row, False, False, 0)
            self.rows.append(
                (
                    place,
                    condition,
                    detail_one,
                    detail_two,
                    tomorrow_label,
                    sun_label,
                )
            )
        self.main_box.pack_start(rows_box, False, False, 0)

        self.footer = make_label("Loading weather...", "footer")
        self.footer.set_margin_top(2)
        self.main_box.pack_start(self.footer, False, False, 0)

        self.setup_card_shell("weather", self.main_box, 470)

    def apply_widget_options(self, _width, _scale):
        show_details = bool(
            self.app.config.get("weather_show_details", True)
        )
        show_tomorrow = bool(
            self.app.config.get("weather_show_tomorrow", True)
        )
        show_sun = bool(
            self.app.config.get("weather_show_sun", True)
        )
        for (
            _place,
            _condition,
            detail_one,
            detail_two,
            tomorrow_label,
            sun_label,
        ) in self.rows:
            detail_one.set_visible(show_details)
            detail_two.set_visible(show_details)
            tomorrow_label.set_visible(show_tomorrow)
            sun_label.set_visible(show_sun)

    def update(self, entries: list[dict]):
        def short_time(value):
            text_value = str(value or "")
            if "T" in text_value:
                return text_value.split("T", 1)[1][:5]
            return text_value[-5:] if len(text_value) >= 5 else ""

        for row, entry in zip(self.rows, entries):
            (
                place,
                condition,
                detail_one,
                detail_two,
                tomorrow_label,
                sun_label,
            ) = row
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
                tomorrow_parts = []
                tomorrow_high = entry.get("tomorrow_high")
                tomorrow_low = entry.get("tomorrow_low")
                if (
                    isinstance(tomorrow_high, (int, float))
                    and isinstance(tomorrow_low, (int, float))
                ):
                    tomorrow_parts.append(
                        f"Tomorrow {entry.get('tomorrow_desc') or 'Weather'} "
                        f"{_fmt_temp(tomorrow_high)} / "
                        f"{_fmt_temp(tomorrow_low)}"
                    )
                    tomorrow_rain = entry.get("tomorrow_rain")
                    if isinstance(tomorrow_rain, (int, float)):
                        tomorrow_parts.append(
                            f"Precipitation {_fmt_num(tomorrow_rain, 0)}%"
                        )
                tomorrow_label.set_text(" · ".join(tomorrow_parts))
                sunrise = short_time(entry.get("sunrise"))
                sunset = short_time(entry.get("sunset"))
                if sunrise or sunset:
                    sun_label.set_text(
                        f"↑ {sunrise or '--:--'} · ↓ {sunset or '--:--'}"
                    )
                else:
                    sun_label.set_text("")
            elif entry.get("loading"):
                place.set_text(label)
                condition.set_text("Loading...")
                detail_one.set_text("")
                detail_two.set_text("")
                tomorrow_label.set_text("")
                sun_label.set_text("")
            else:
                place.set_text(label)
                condition.set_text("Weather unavailable")
                detail_one.set_text("Retrying automatically")
                detail_two.set_text("")
                tomorrow_label.set_text("")
                sun_label.set_text("")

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


class StatusCard(CardCustomizationMixin):
    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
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
        self.header = header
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
        header.pack_end(
            make_gear_button(
                self._on_card_settings_clicked,
                "PC Status settings",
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
        self.top_box = top_box

        cpu_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        cpu_heading = make_label("TOP CPU", "topheading")
        self.cpu_list = make_label("", "toplist")
        cpu_column.pack_start(cpu_heading, False, False, 0)
        cpu_column.pack_start(self.cpu_list, False, False, 0)
        top_box.pack_start(cpu_column, False, False, 0)
        self.cpu_column = cpu_column

        memory_column = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=2
        )
        memory_heading = make_label("TOP MEMORY", "topheading")
        self.memory_list = make_label("", "toplist")
        memory_column.pack_start(memory_heading, False, False, 0)
        memory_column.pack_start(self.memory_list, False, False, 0)
        top_box.pack_start(memory_column, False, False, 0)
        self.memory_column = memory_column

        main_box.pack_start(top_box, False, False, 0)
        self.setup_card_shell("status", main_box, 600)

    def apply_widget_options(self, _width, _scale):
        show_details = bool(
            self.app.config.get("status_show_details", True)
        )
        for label in self.details.values():
            label.set_visible(show_details)
        show_cpu = bool(
            self.app.config.get("status_show_top_cpu", True)
        )
        show_memory = bool(
            self.app.config.get("status_show_top_memory", True)
        )
        self.cpu_column.set_visible(show_cpu)
        self.memory_column.set_visible(show_memory)
        self.top_box.set_visible(show_cpu or show_memory)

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


class CurrencyCard(CardCustomizationMixin):
    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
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
        self.header = header
        header.set_hexpand(True)
        title = make_label("CURRENCY", "title")
        title.set_hexpand(True)
        title.set_halign(Gtk.Align.START)
        title.set_valign(Gtk.Align.CENTER)
        header.pack_start(title, True, True, 0)

        tabs = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        tabs.set_halign(Gtk.Align.END)
        tabs.set_valign(Gtk.Align.CENTER)
        self.tabs = tabs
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
        right_box.pack_start(
            make_gear_button(
                self._on_card_settings_clicked,
                "Currency settings",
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

        self.setup_card_shell("currency", main_box, 470)

    def apply_widget_options(self, width, scale):
        show_chart = bool(
            self.app.config.get("currency_show_chart", True)
        )
        chart_height = max(40, int(round(86.0 * scale)))
        chart_width = max(
            120, int(round(width - 48.0 * scale))
        )
        self.chart.set_size_request(chart_width, chart_height)
        self.chart.set_visible(show_chart)
        self.chart.queue_draw()
        self.tabs.set_visible(
            bool(self.app.config.get("currency_show_ranges", True))
        )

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


class CustomAppsCard(CardCustomizationMixin):
    COLUMNS = 3

    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
        self.columns = self._configured_columns()
        self._last_columns = self.columns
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
        self.header = header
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
        header.pack_end(
            make_gear_button(
                self._on_card_settings_clicked,
                "Custom Apps settings",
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
        self.setup_card_shell("apps", self.main_box, 470)
        self.refresh_apps()

    def _configured_columns(self):
        try:
            value = int(self.app.config.get("apps_columns", 3))
        except (TypeError, ValueError):
            value = 3
        return min(6, max(2, value))

    def apply_widget_options(self, _width, _scale):
        columns = self._configured_columns()
        if columns != self._last_columns:
            self.columns = columns
            self._last_columns = columns
            self.refresh_apps()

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
                index % self.columns,
                index // self.columns,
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


class CalendarCard(CardCustomizationMixin):
    WEEKDAY_LABELS = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")

    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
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
        self.header = title_row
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
        title_right.pack_start(
            make_gear_button(
                self._on_card_settings_clicked,
                "Calendar settings",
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
        self.prev_button = prev_button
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
        self.next_button = next_button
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

        self.bind_card_frame("calendar", main_box, 470)
        self._render()
        self.setup_card_shell("calendar", main_box, 470)

    def apply_widget_options(self, _width, scale):
        show_controls = bool(
            self.app.config.get("calendar_show_controls", True)
        )
        self.today_button.set_visible(show_controls)
        self.prev_button.set_visible(show_controls)
        self.next_button.set_visible(show_controls)
        row_height = max(18, int(round(24.0 * scale)))
        for child in self.day_grid.get_children():
            child.set_size_request(0, row_height)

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
        high_priority_dates = {}
        if bool(self.app.config.get("calendar_show_priority", True)):
            for item in getattr(self.app, "todos", []):
                if item.get("done") or item.get("priority") != "high":
                    continue
                due_text = str(item.get("due") or "").strip()
                if not due_text:
                    continue
                try:
                    due_date = datetime.date.fromisoformat(due_text)
                except ValueError:
                    continue
                high_priority_dates.setdefault(due_date, []).append(
                    str(item.get("text") or "Task")
                )
        first = datetime.date(self.view_year, self.view_month, 1)
        start = first - datetime.timedelta(days=first.weekday())
        for index in range(42):
            day = start + datetime.timedelta(days=index)
            label = make_label(str(day.day), "cal-day", xalign=0.5)
            label.set_yalign(0.5)
            label.set_size_request(
                0,
                max(
                    18,
                    int(
                        round(
                            24.0
                            * self._widget_map_value(
                                "widget_scale", 1.0
                            )
                        )
                    ),
                ),
            )
            context = label.get_style_context()
            if day.month != self.view_month:
                context.add_class("cal-day-other")
            if day.weekday() >= 5:
                context.add_class("cal-weekend")
            if day == self.today:
                context.add_class("cal-day-today")
            if day in high_priority_dates:
                context.add_class(
                    "cal-day-high-a"
                    if day.toordinal() % 2 == 0
                    else "cal-day-high-b"
                )
                titles = high_priority_dates[day]
                tooltip = "High priority due: " + " · ".join(titles[:3])
                if len(titles) > 3:
                    tooltip += f" · +{len(titles) - 3} more"
                label.set_tooltip_text(tooltip)
            self.day_grid.attach(
                label, index % 7, index // 7, 1, 1
            )
            label.show()

    def destroy(self):
        self.window.destroy()


class DeepSeekCard(CardCustomizationMixin):
    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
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
        self.header = header
        title = make_label(f"DEEPSEEK · LAST {hours}H", "title")
        self.title = title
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
        header.pack_end(
            make_gear_button(
                self._on_card_settings_clicked,
                "DeepSeek settings",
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

        self.setup_card_shell("deepseek", main_box, 600)

    def apply_widget_options(self, _width, _scale):
        show_details = bool(
            self.app.config.get("deepseek_show_details", True)
        )
        for label in self.details.values():
            label.set_visible(show_details)
        try:
            hours = int(self.app.config.get("deepseek_window_hours", 24))
        except (TypeError, ValueError):
            hours = 24
        self.title.set_text(f"DEEPSEEK · LAST {hours}H")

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


class DiskCard(CardCustomizationMixin):
    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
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
        self.header = header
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
        header.pack_end(
            make_gear_button(
                self._on_card_settings_clicked,
                "Disk settings",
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
        self.pie_column = pie_column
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

        self.setup_card_shell("disk", main_box, 600)

    def apply_widget_options(self, _width, scale):
        self.pie_chart.set_size_request(
            max(80, int(round(150.0 * scale))),
            max(50, int(round(104.0 * scale))),
        )
        self.pie_column.set_visible(
            bool(self.app.config.get("disk_show_pie", True))
        )
        show_files = bool(self.app.config.get("disk_show_files", True))
        self.files_heading.set_visible(show_files)
        self.files_label.set_visible(show_files)
        self.pie_chart.queue_draw()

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
        scale = self._widget_map_value("widget_scale", 1.0)
        depth = 13.0 * scale
        radius_x = min(width * 0.38, 56.0 * scale)
        radius_y = radius_x * 0.50
        center_x = width / 2.0
        center_y = (height - depth) / 2.0

        colors = self.app.colors or {}
        accent = resolve_widget_accent(colors, self.app.config, "disk")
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


class TodoCard(CardCustomizationMixin):
    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
        self._rendering = False
        self._rendered_show_completed = bool(
            app.config.get("todo_show_completed", True)
        )
        self.window = create_layer_window(
            monitor,
            "omarchy-todo-widget",
            460,
            {
                GtkLayerShell.Edge.TOP: True,
                GtkLayerShell.Edge.LEFT: True,
            },
            {
                GtkLayerShell.Edge.TOP: app.config["margins"]["top"],
                GtkLayerShell.Edge.LEFT: app.config["margins"]["left"],
            },
        )
        GtkLayerShell.set_keyboard_mode(
            self.window, GtkLayerShell.KeyboardMode.ON_DEMAND
        )
        self.window.set_accept_focus(True)

        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        main_box.get_style_context().add_class("card")
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.header = header
        title = make_label("TO DO", "title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        header.pack_end(
            make_update_button(
                lambda: self.app.refresh_widget("todo"),
                "Reload to-do list",
            ),
            False,
            False,
            0,
        )
        header.pack_end(
            make_gear_button(
                self._on_card_settings_clicked,
                "To Do settings",
            ),
            False,
            False,
            0,
        )
        main_box.pack_start(header, False, False, 0)

        add_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.add_entry = Gtk.Entry()
        self.add_entry.set_placeholder_text("Add a task")
        self.add_entry.set_max_length(200)
        self.add_entry.set_tooltip_text("Press Enter to add")
        self.add_entry.set_hexpand(True)
        self.add_entry.get_style_context().add_class("todo-add-entry")
        self.add_entry.connect("activate", self._on_add_activate)
        add_button = Gtk.Button(label="Add")
        add_button.set_relief(Gtk.ReliefStyle.NONE)
        add_button.set_can_focus(False)
        add_button.set_focus_on_click(False)
        add_button.get_style_context().add_class("yt-btn")
        add_button.connect("clicked", self._on_add_clicked)
        add_row.pack_start(self.add_entry, True, True, 0)
        add_row.pack_start(add_button, False, False, 0)
        main_box.pack_start(add_row, False, False, 0)

        self.empty_label = make_label("No tasks yet", "footer")
        self.empty_label.set_xalign(0.0)
        main_box.pack_start(self.empty_label, False, False, 0)

        self.scroll = Gtk.ScrolledWindow()
        self.scroll.set_policy(
            Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC
        )
        self.scroll.set_max_content_height(240)
        self.scroll.set_propagate_natural_height(True)
        self.scroll.get_style_context().add_class("todo-scroll")
        self.rows_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.scroll.add(self.rows_box)
        main_box.pack_start(self.scroll, False, False, 0)

        self.setup_card_shell("todo", main_box, 520)
        self.render()

    def apply_widget_options(self, _width, scale):
        try:
            rows = int(self.app.config.get("todo_visible_rows", 8))
        except (TypeError, ValueError):
            rows = 8
        rows = min(30, max(2, rows))
        self.scroll.set_max_content_height(
            max(60, int(round(rows * 30.0 * scale)))
        )
        show_completed = bool(
            self.app.config.get("todo_show_completed", True)
        )
        if show_completed != self._rendered_show_completed:
            self._rendered_show_completed = show_completed
            self.render()

    def _refresh_geometry(self):
        self.app.refresh_bubble_geometry()
        return False

    def render(self):
        self._rendering = True
        try:
            for child in list(self.rows_box.get_children()):
                child.destroy()
            todos = self.app.todos
            show_completed = bool(
                self.app.config.get("todo_show_completed", True)
            )
            self._rendered_show_completed = show_completed
            show_priority = bool(
                self.app.config.get("todo_show_priority", True)
            )
            show_due = bool(
                self.app.config.get("todo_show_due", True)
            )
            sort_priority = bool(
                self.app.config.get("todo_sort_priority", True)
            )
            visible_todos = [
                item
                for item in todos
                if show_completed or not item.get("done", False)
            ]
            if sort_priority:
                rank = {"high": 0, "medium": 1, "low": 2, "none": 3}
                visible_todos.sort(
                    key=lambda item: (
                        1 if item.get("done") else 0,
                        rank.get(str(item.get("priority") or "none"), 3),
                        str(item.get("due") or "9999-99-99"),
                        int(item.get("id", 0)),
                    )
                )
            for item in visible_todos:
                todo_id = item["id"]
                done = bool(item.get("done", False))
                row = Gtk.Box(
                    orientation=Gtk.Orientation.HORIZONTAL, spacing=5
                )
                check = Gtk.CheckButton()
                check.set_active(done)
                check.set_can_focus(False)
                check.set_tooltip_text(
                    "Mark incomplete" if done else "Mark complete"
                )
                check.get_style_context().add_class("todo-check")
                check.connect("toggled", self._on_todo_toggled, todo_id)
                entry = Gtk.Entry()
                entry.set_text(item["text"])
                entry.set_hexpand(True)
                entry.set_max_length(200)
                entry.set_tooltip_text("Edit task")
                entry.get_style_context().add_class("todo-entry")
                if done:
                    entry.get_style_context().add_class("done")
                entry.connect(
                    "changed", self._on_todo_text_changed, todo_id
                )
                entry.connect(
                    "focus-out-event", self._on_todo_focus_out, todo_id
                )
                entry.connect(
                    "activate", self._on_todo_entry_activate, todo_id
                )
                priority_button = None
                if show_priority:
                    priority = str(item.get("priority") or "none")
                    if priority not in TODO_PRIORITY_VALUES:
                        priority = "none"
                    priority_button = Gtk.Button(
                        label=TODO_PRIORITY_LABELS.get(priority, "NONE")
                    )
                    priority_button.set_relief(Gtk.ReliefStyle.NONE)
                    priority_button.set_can_focus(False)
                    priority_button.set_focus_on_click(False)
                    priority_button.set_tooltip_text(
                        "Cycle task priority (" + priority + ")"
                    )
                    priority_button.get_style_context().add_class(
                        "range-btn"
                    )
                    priority_button.get_style_context().add_class(
                        f"todo-priority-{priority}"
                    )
                    priority_button.connect(
                        "clicked", self._on_todo_priority_clicked, todo_id
                    )
                due_entry = None
                if show_due:
                    due_entry = Gtk.Entry()
                    due_entry.set_text(str(item.get("due") or ""))
                    due_entry.set_placeholder_text("Due date")
                    due_entry.set_max_length(10)
                    due_entry.set_width_chars(10)
                    due_entry.set_tooltip_text("Due date (YYYY-MM-DD)")
                    due_entry.get_style_context().add_class("todo-entry")
                    due_entry.get_style_context().add_class(
                        "todo-date-entry"
                    )
                    due_entry.connect(
                        "activate", self._on_todo_due_activate, todo_id
                    )
                    due_entry.connect(
                        "key-press-event",
                        self._on_todo_due_key_press,
                        todo_id,
                    )
                    due_entry.connect(
                        "focus-out-event",
                        self._on_todo_due_focus_out,
                        todo_id,
                    )
                delete = Gtk.Button()
                delete.set_relief(Gtk.ReliefStyle.NONE)
                delete.set_can_focus(False)
                delete.set_focus_on_click(False)
                delete.set_tooltip_text("Delete task")
                delete.get_style_context().add_class("update-btn")
                delete.get_style_context().add_class("todo-delete")
                delete.add(
                    Gtk.Image.new_from_icon_name(
                        "user-trash-symbolic", Gtk.IconSize.MENU
                    )
                )
                delete.connect(
                    "clicked", self._on_todo_delete_clicked, todo_id
                )
                row.pack_start(check, False, False, 0)
                row.pack_start(entry, True, True, 0)
                if priority_button is not None:
                    row.pack_start(priority_button, False, False, 0)
                if due_entry is not None:
                    row.pack_start(due_entry, False, False, 0)
                row.pack_end(delete, False, False, 0)
                self.rows_box.pack_start(row, False, False, 0)
            if visible_todos:
                self.empty_label.hide()
                self.rows_box.show_all()
                self.scroll.show_all()
            else:
                self.scroll.hide()
                self.empty_label.set_text(
                    "No open tasks" if todos else "No tasks yet"
                )
                self.empty_label.show()
            self.window.queue_resize()
        finally:
            self._rendering = False
        GLib.timeout_add(80, self._refresh_geometry)

    def _on_add_activate(self, _entry):
        self._add_from_entry()

    def _on_add_clicked(self, _button):
        self._add_from_entry()

    def _add_from_entry(self):
        if self.app.add_todo(self.add_entry.get_text()):
            self.add_entry.set_text("")
        self.add_entry.grab_focus()

    def _on_todo_toggled(self, button, todo_id):
        if self._rendering:
            return
        self.app.set_todo_done(todo_id, bool(button.get_active()))

    def _on_todo_text_changed(self, entry, todo_id):
        if self._rendering:
            return
        text = entry.get_text()
        if text.strip():
            self.app.set_todo_text(todo_id, text)

    def _normalize_todo_entry(self, entry, todo_id):
        item = self.app.get_todo(todo_id)
        if item is None:
            return
        if not entry.get_text().strip():
            entry.set_text(item["text"])
        elif entry.get_text() != item["text"]:
            entry.set_text(item["text"])

    def _on_todo_focus_out(self, entry, _event, todo_id):
        if self._rendering:
            return False
        self._normalize_todo_entry(entry, todo_id)
        return False

    def _on_todo_entry_activate(self, entry, todo_id):
        if self._rendering:
            return
        self._normalize_todo_entry(entry, todo_id)

    def _on_todo_priority_clicked(self, _button, todo_id):
        if self._rendering:
            return
        item = self.app.get_todo(todo_id)
        if item is None:
            return
        current = str(item.get("priority") or "none")
        if current not in TODO_PRIORITY_CYCLE:
            current = "none"
        index = TODO_PRIORITY_CYCLE.index(current)
        next_priority = TODO_PRIORITY_CYCLE[
            (index + 1) % len(TODO_PRIORITY_CYCLE)
        ]
        self.app.set_todo_priority(todo_id, next_priority)

    def _apply_todo_due(self, entry, todo_id):
        if self._rendering:
            return
        item = self.app.get_todo(todo_id)
        if item is None:
            return
        normalized = _normalize_due_date(entry.get_text())
        context = entry.get_style_context()
        if normalized is None:
            context.add_class("invalid")
            entry.set_text(str(item.get("due") or ""))
            return
        context.remove_class("invalid")
        if entry.get_text() != normalized:
            entry.set_text(normalized)
        if normalized != str(item.get("due") or ""):
            self.app.set_todo_due(todo_id, normalized)

    def _on_todo_due_activate(self, entry, todo_id):
        self._apply_todo_due(entry, todo_id)

    def _on_todo_due_key_press(self, entry, event, todo_id):
        if event.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self._apply_todo_due(entry, todo_id)
            return True
        return False

    def _on_todo_due_focus_out(self, entry, _event, todo_id):
        self._apply_todo_due(entry, todo_id)
        return False

    def _on_todo_delete_clicked(self, _button, todo_id):
        self.app.delete_todo(todo_id)

    def destroy(self):
        self.window.destroy()


class NotesCard(CardCustomizationMixin):
    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
        self.selected_id = None
        self.search_text = ""
        self._rendering = False
        self._dirty = False
        self._save_timer_id = None
        self._graph_layout = {}
        self._graph_signature = None
        self._graph_nodes = {}
        self._graph_edges = []
        self._graph_hit_nodes = []
        self._rows_by_id = {}
        self.window = create_layer_window(
            monitor, "omarchy-notes-widget", 600, {}, {}
        )
        GtkLayerShell.set_keyboard_mode(
            self.window, GtkLayerShell.KeyboardMode.ON_DEMAND
        )
        self.window.set_accept_focus(True)

        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        main_box.get_style_context().add_class("card")
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.header = header
        title = make_label("NOTES", "title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        header.pack_end(
            make_update_button(
                lambda: self.app.refresh_widget("notes"),
                "Reload notes",
            ),
            False,
            False,
            0,
        )
        header.pack_end(
            make_gear_button(
                self._on_card_settings_clicked,
                "Notes settings",
            ),
            False,
            False,
            0,
        )
        main_box.pack_start(header, False, False, 0)

        self.graph_section = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=0
        )
        self.graph = Gtk.DrawingArea()
        self.graph.set_size_request(552, 150)
        self.graph.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self.graph.connect("draw", self._on_graph_draw)
        self.graph.connect("button-press-event", self._on_graph_click)
        self.graph_section.pack_start(self.graph, False, False, 0)
        main_box.pack_start(self.graph_section, False, False, 0)

        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.sidebar = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=4
        )
        self.sidebar.set_size_request(170, -1)
        self.sidebar.get_style_context().add_class("notes-sidebar")
        search_row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=4
        )
        self.search_entry = Gtk.Entry()
        self.search_entry.set_placeholder_text("Search notes")
        self.search_entry.set_max_length(60)
        self.search_entry.set_hexpand(True)
        self.search_entry.get_style_context().add_class("notes-search")
        self.search_entry.connect("changed", self._on_search_changed)
        new_button = Gtk.Button(label="+")
        new_button.set_relief(Gtk.ReliefStyle.NONE)
        new_button.set_can_focus(False)
        new_button.set_focus_on_click(False)
        new_button.set_tooltip_text("New note")
        new_button.set_size_request(28, -1)
        new_button.get_style_context().add_class("range-btn")
        new_button.connect("clicked", self._on_new_note_clicked)
        search_row.pack_start(self.search_entry, True, True, 0)
        search_row.pack_start(new_button, False, False, 0)
        self.sidebar.pack_start(search_row, False, False, 0)

        self.list_scroll = Gtk.ScrolledWindow()
        self.list_scroll.set_policy(
            Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC
        )
        self.list_scroll.set_max_content_height(180)
        self.list_scroll.set_propagate_natural_height(True)
        self.list_scroll.get_style_context().add_class(
            "notes-list-scroll"
        )
        self.list_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=3
        )
        self.list_scroll.add(self.list_box)
        self.sidebar.pack_start(self.list_scroll, False, False, 0)
        content.pack_start(self.sidebar, False, False, 0)

        editor = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        editor.set_hexpand(True)
        editor_header = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=4
        )
        self.title_entry = Gtk.Entry()
        self.title_entry.set_placeholder_text("Note title")
        self.title_entry.set_max_length(200)
        self.title_entry.set_hexpand(True)
        self.title_entry.get_style_context().add_class(
            "notes-title-entry"
        )
        self.title_entry.connect("changed", self._on_title_changed)
        self.title_entry.connect(
            "focus-out-event", self._on_title_focus_out
        )
        self.delete_button = Gtk.Button(label="Delete")
        self.delete_button.set_relief(Gtk.ReliefStyle.NONE)
        self.delete_button.set_can_focus(False)
        self.delete_button.set_focus_on_click(False)
        self.delete_button.set_tooltip_text("Delete note")
        self.delete_button.get_style_context().add_class("range-btn")
        self.delete_button.connect(
            "clicked", self._on_delete_note_clicked
        )
        editor_header.pack_start(self.title_entry, True, True, 0)
        editor_header.pack_end(
            self.delete_button, False, False, 0
        )
        editor.pack_start(editor_header, False, False, 0)

        self.body_scroll = Gtk.ScrolledWindow()
        self.body_scroll.set_policy(
            Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC
        )
        self.body_scroll.set_min_content_height(190)
        self.body_scroll.get_style_context().add_class(
            "notes-body-scroll"
        )
        self.body_view = Gtk.TextView()
        self.body_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.body_view.set_left_margin(5)
        self.body_view.set_right_margin(5)
        self.body_view.set_top_margin(5)
        self.body_view.set_bottom_margin(5)
        self.body_view.set_pixels_below_lines(2)
        self.body_view.get_style_context().add_class(
            "notes-textview"
        )
        self.body_buffer = self.body_view.get_buffer()
        self.body_buffer.connect("changed", self._on_body_changed)
        self.body_scroll.add(self.body_view)
        editor.pack_start(self.body_scroll, False, False, 0)
        content.pack_start(editor, True, True, 0)
        main_box.pack_start(content, False, False, 0)

        self.footer = make_label("Local notebook", "footer")
        main_box.pack_start(self.footer, False, False, 0)

        self.setup_card_shell("notes", main_box, 600)
        self.render()

    def apply_widget_options(self, width, scale):
        self.graph_section.set_visible(
            bool(self.app.config.get("notes_show_graph", True))
        )
        self.sidebar.set_visible(
            bool(self.app.config.get("notes_show_sidebar", True))
        )
        try:
            graph_height = float(
                self.app.config.get("notes_graph_height", 150)
            )
        except (TypeError, ValueError):
            graph_height = 150.0
        graph_height = max(80.0, min(260.0, graph_height))
        graph_width = max(160, int(round(width - 48.0 * scale)))
        self.graph.set_size_request(
            graph_width, max(80, int(round(graph_height * scale)))
        )
        self.body_scroll.set_min_content_height(
            max(120, int(round(190.0 * scale)))
        )
        self.list_scroll.set_max_content_height(
            max(80, int(round(180.0 * scale)))
        )
        self._update_graph()
        self.window.queue_resize()

    def _selected_note(self):
        if self.selected_id is None:
            return None
        return self.app.get_note(self.selected_id)

    def _focus_title(self):
        if self.title_entry.get_sensitive():
            self.title_entry.grab_focus()
            self.title_entry.select_region(
                0, len(self.title_entry.get_text())
            )
        return False

    def _focus_body(self):
        if self.body_view.get_sensitive():
            self.body_view.grab_focus()
        return False

    def _clear_list(self):
        for child in list(self.list_box.get_children()):
            child.destroy()
        self._rows_by_id = {}

    def _render_all(self):
        self._rendering = True
        try:
            notes = self.app.notes
            if self.selected_id is None or not any(
                int(note.get("id", 0)) == int(self.selected_id)
                for note in notes
            ):
                self.selected_id = (
                    int(notes[0]["id"]) if notes else None
                )
            self._render_sidebar()
            self._render_editor()
            self._update_graph()
        finally:
            self._rendering = False

    def render(self):
        self._render_all()

    def _render_sidebar(self):
        self._clear_list()
        notes = self.app.notes
        query = self.search_text
        visible = []
        for note in notes:
            title = str(note.get("title") or "Untitled")
            body = str(note.get("body") or "")
            if query and (
                query not in title.casefold()
                and query not in body.casefold()
            ):
                continue
            visible.append(note)
        visible.sort(key=lambda item: str(item.get("title") or "").casefold())
        if not visible:
            empty_text = (
                "No matching notes" if query else "No notes yet"
            )
            self.list_box.pack_start(
                make_label(empty_text, "footer"), False, False, 0
            )
        else:
            for note in visible:
                note_id = int(note["id"])
                button = Gtk.Button()
                button.set_relief(Gtk.ReliefStyle.NONE)
                button.set_can_focus(False)
                button.set_focus_on_click(False)
                button.get_style_context().add_class("notes-row")
                if note_id == self.selected_id:
                    button.get_style_context().add_class("active")
                title_label = make_label(
                    str(note.get("title") or "Untitled"),
                    "notes-row-title",
                )
                title_label.set_ellipsize(Pango.EllipsizeMode.END)
                title_label.set_max_width_chars(22)
                button.add(title_label)
                link_count = len(
                    _extract_note_links(str(note.get("body") or ""))
                )
                button.set_tooltip_text(
                    f"{link_count} links · Updated "
                    + time.strftime(
                        "%H:%M",
                        time.localtime(
                            float(note.get("updated") or 0.0)
                        ),
                    )
                )
                button.connect(
                    "clicked", self._on_note_row_clicked, note_id
                )
                self.list_box.pack_start(button, False, False, 0)
                self._rows_by_id[note_id] = title_label
        self.list_box.show_all()
        if self.list_scroll.get_visible():
            self.list_scroll.queue_resize()

    def _render_editor(self):
        self._rendering = True
        try:
            note = self._selected_note()
            if note is None:
                self.title_entry.set_sensitive(False)
                self.body_view.set_sensitive(False)
                self.delete_button.set_sensitive(False)
                self.title_entry.set_text("")
                self.body_buffer.set_text("")
                return
            self.title_entry.set_sensitive(True)
            self.body_view.set_sensitive(True)
            self.delete_button.set_sensitive(True)
            self.title_entry.set_text(str(note.get("title") or "Untitled"))
            self.body_buffer.set_text(str(note.get("body") or ""))
        finally:
            self._rendering = False

    def _on_search_changed(self, entry):
        if self._rendering:
            return
        self.search_text = entry.get_text().strip().casefold()
        self._render_sidebar()

    def _on_note_row_clicked(self, _button, note_id):
        if self._rendering:
            return
        self.selected_id = int(note_id)
        self._render_all()

    def _on_new_note_clicked(self, _button):
        if self._dirty:
            self._flush_save()
        new_id = self.app.add_note()
        self.search_text = ""
        self.search_entry.set_text("")
        self.selected_id = new_id
        self._render_all()
        GLib.timeout_add(140, self._focus_title)

    def _on_delete_note_clicked(self, _button):
        if self.selected_id is None:
            return
        if self._dirty:
            self._flush_save()
        notes = sorted(
            self.app.notes,
            key=lambda item: str(item.get("title") or "").casefold(),
        )
        ids = [int(note["id"]) for note in notes]
        current = int(self.selected_id)
        next_id = None
        if current in ids:
            index = ids.index(current)
            if index + 1 < len(ids):
                next_id = ids[index + 1]
            elif index > 0:
                next_id = ids[index - 1]
        self.app.delete_note(current)
        self.selected_id = next_id
        self._render_all()

    def _update_row_title(self, note_id):
        label = self._rows_by_id.get(int(note_id))
        if label is None:
            return
        note = self.app.get_note(note_id)
        if note is not None:
            label.set_text(str(note.get("title") or "Untitled"))

    def _on_title_changed(self, entry):
        if self._rendering:
            return
        note = self._selected_note()
        if note is None:
            return
        title = entry.get_text().strip()
        if not title:
            return
        if self.app.update_note(note["id"], title=title, persist=False):
            self._dirty = True
            self._schedule_save()
            self._update_row_title(note["id"])
            self._update_graph()

    def _on_title_focus_out(self, entry, _event):
        if self._rendering:
            return False
        note = self._selected_note()
        if note is not None and not entry.get_text().strip():
            entry.set_text("Untitled")
        return False

    def _on_body_changed(self, buffer):
        if self._rendering:
            return
        note = self._selected_note()
        if note is None:
            return
        body = buffer.get_text(
            buffer.get_start_iter(), buffer.get_end_iter(), True
        )
        if self.app.update_note(note["id"], body=body, persist=False):
            self._dirty = True
            self._schedule_save()
            self._update_graph()

    def _schedule_save(self):
        if self._save_timer_id is not None:
            try:
                GLib.source_remove(self._save_timer_id)
            except Exception:
                pass
        self._save_timer_id = GLib.timeout_add(450, self._flush_save)

    def _flush_save(self):
        self._save_timer_id = None
        if self._dirty:
            self._dirty = False
            self.app.save_notes_now()
        return False

    def _update_graph(self):
        notes = self.app.notes
        show_unresolved = bool(
            self.app.config.get("notes_show_unresolved", True)
        )
        note_by_title = {}
        for note in notes:
            title = str(note.get("title") or "Untitled").strip().casefold()
            note_by_title.setdefault(title, f"note:{int(note['id'])}")
        nodes = {}
        edges = set()
        unresolved = set()
        for note in notes:
            key = f"note:{int(note['id'])}"
            nodes[key] = {
                "label": str(note.get("title") or "Untitled"),
                "ghost": False,
                "note_id": int(note["id"]),
            }
            for target in _extract_note_links(str(note.get("body") or "")):
                target_key = note_by_title.get(target.casefold())
                if target_key:
                    if target_key != key:
                        edges.add((key, target_key))
                else:
                    unresolved.add(target.casefold())
                    if show_unresolved:
                        ghost_key = "ghost:" + target.casefold()
                        nodes.setdefault(
                            ghost_key,
                            {
                                "label": target,
                                "ghost": True,
                                "note_id": None,
                            },
                        )
                        edges.add((key, ghost_key))
        edge_list = sorted(edges)
        signature = (
            tuple(sorted(nodes)),
            tuple(edge_list),
        )
        if signature != self._graph_signature:
            self._graph_signature = signature
            self._graph_layout = self._compute_graph_layout(
                nodes, edge_list
            )
        self._graph_nodes = nodes
        self._graph_edges = edge_list
        backlink_count = 0
        if self.selected_id is not None:
            selected_key = f"note:{int(self.selected_id)}"
            backlink_count = sum(
                1
                for source, target in edge_list
                if target == selected_key
                and not source.startswith("ghost:")
            )
        if notes:
            parts = [
                f"{len(notes)} notes",
                f"{len(edge_list)} links",
            ]
            if self.selected_id is not None:
                parts.append(f"{backlink_count} backlinks")
            if unresolved:
                parts.append(f"{len(unresolved)} unresolved")
            self.footer.set_text(" · ".join(parts))
        else:
            self.footer.set_text("Local notebook · add a note to begin")
        if hasattr(self, "graph"):
            self.graph.queue_draw()

    def _compute_graph_layout(self, nodes, edges):
        keys = list(nodes)
        if not keys:
            return {}
        old = self._graph_layout
        positions = {}
        for index, key in enumerate(keys):
            if key in old:
                positions[key] = [old[key][0], old[key][1]]
            else:
                angle = math.tau * index / max(1, len(keys))
                positions[key] = [
                    0.5 + 0.28 * math.cos(angle),
                    0.5 + 0.28 * math.sin(angle),
                ]
        if len(keys) == 1:
            return {keys[0]: (0.5, 0.5)}
        k = math.sqrt(1.0 / len(keys))
        iterations = 90
        for step in range(iterations):
            displacement = {key: [0.0, 0.0] for key in keys}
            for index_a in range(len(keys)):
                key_a = keys[index_a]
                xa, ya = positions[key_a]
                for index_b in range(index_a + 1, len(keys)):
                    key_b = keys[index_b]
                    xb, yb = positions[key_b]
                    dx = xa - xb
                    dy = ya - yb
                    distance = math.hypot(dx, dy)
                    if distance < 0.001:
                        dx = 0.001 * (index_a - index_b + 1)
                        dy = 0.001
                        distance = math.hypot(dx, dy)
                    force = (k * k) / distance
                    ux = dx / distance
                    uy = dy / distance
                    displacement[key_a][0] += ux * force
                    displacement[key_a][1] += uy * force
                    displacement[key_b][0] -= ux * force
                    displacement[key_b][1] -= uy * force
            for source, target in edges:
                if source not in positions or target not in positions:
                    continue
                dx = positions[source][0] - positions[target][0]
                dy = positions[source][1] - positions[target][1]
                distance = max(0.001, math.hypot(dx, dy))
                force = (distance * distance) / k
                ux = dx / distance
                uy = dy / distance
                displacement[source][0] -= ux * force
                displacement[source][1] -= uy * force
                displacement[target][0] += ux * force
                displacement[target][1] += uy * force
            temperature = max(
                0.005,
                0.09 * (1.0 - step / max(1, iterations - 1)),
            )
            for key in keys:
                displacement[key][0] += (
                    0.5 - positions[key][0]
                ) * 0.018
                displacement[key][1] += (
                    0.5 - positions[key][1]
                ) * 0.018
                dx, dy = displacement[key]
                length = math.hypot(dx, dy)
                if length > 0.0:
                    step_length = min(length, temperature)
                    positions[key][0] += dx / length * step_length
                    positions[key][1] += dy / length * step_length
                positions[key][0] = min(
                    0.94, max(0.06, positions[key][0])
                )
                positions[key][1] = min(
                    0.94, max(0.06, positions[key][1])
                )
        return {key: (values[0], values[1]) for key, values in positions.items()}

    def _on_graph_draw(self, widget, cr):
        width = widget.get_allocated_width()
        height = widget.get_allocated_height()
        if width <= 4 or height <= 4:
            return False
        colors = self.app.colors or {}
        foreground = colors.get("foreground", "#d4be98")
        background = colors.get("background", "#282828")
        accent = resolve_widget_accent(colors, self.app.config, "notes")
        fr, fg, fb = _hex_to_rgb(foreground)
        br, bg, bb = _hex_to_rgb(background)
        ar, ag, ab = _hex_to_rgb(accent)
        opacity = self.app.opacity
        scale = self._widget_map_value("widget_scale", 1.0)
        radius = 10.0
        cr.new_path()
        cr.arc(radius, radius, radius, math.pi, 1.5 * math.pi)
        cr.arc(width - radius, radius, radius, 1.5 * math.pi, math.tau)
        cr.arc(
            width - radius,
            height - radius,
            radius,
            0.0,
            0.5 * math.pi,
        )
        cr.arc(radius, height - radius, radius, 0.5 * math.pi, math.pi)
        cr.close_path()
        cr.set_source_rgba(
            br / 255.0, bg / 255.0, bb / 255.0, 0.28 * opacity
        )
        cr.fill()
        cr.set_source_rgba(
            fr / 255.0, fg / 255.0, fb / 255.0, 0.10 * opacity
        )
        cr.set_line_width(1.0)
        cr.stroke()
        cr.set_source_rgba(
            fr / 255.0, fg / 255.0, fb / 255.0, 0.05 * opacity
        )
        for gx in range(0, int(width) + 1, 24):
            for gy in range(0, int(height) + 1, 24):
                cr.arc(gx, gy, 0.6, 0.0, math.tau)
                cr.fill()
        if not self._graph_nodes:
            cr.set_source_rgba(
                fr / 255.0, fg / 255.0, fb / 255.0, 0.55 * opacity
            )
            cr.select_font_face(
                "JetBrainsMono Nerd Font Mono",
                cairo.FONT_SLANT_NORMAL,
                cairo.FONT_WEIGHT_NORMAL,
            )
            cr.set_font_size(max(8.0, 10.0 * scale))
            cr.move_to(14.0, height / 2.0 + 3.0)
            cr.show_text("No notes yet · create one below")
            self._graph_hit_nodes = []
            return False
        pad_x = 18.0
        pad_top = 14.0
        pad_bottom = 26.0

        def node_xy(key):
            nx, ny = self._graph_layout.get(key, (0.5, 0.5))
            return (
                pad_x + nx * (width - 2.0 * pad_x),
                pad_top + ny * (height - pad_top - pad_bottom),
            )

        for source, target in self._graph_edges:
            if source not in self._graph_layout or target not in self._graph_layout:
                continue
            x1, y1 = node_xy(source)
            x2, y2 = node_xy(target)
            ghost_edge = source.startswith(
                "ghost:"
            ) or target.startswith("ghost:")
            if ghost_edge:
                cr.set_source_rgba(
                    fr / 255.0, fg / 255.0, fb / 255.0, 0.28 * opacity
                )
                cr.set_dash([3.0, 3.0])
            else:
                cr.set_source_rgba(
                    ar / 255.0, ag / 255.0, ab / 255.0, 0.34 * opacity
                )
                cr.set_dash([])
            cr.set_line_width(1.1)
            cr.move_to(x1, y1)
            cr.line_to(x2, y2)
            cr.stroke()
        cr.set_dash([])
        selected_key = (
            f"note:{int(self.selected_id)}"
            if self.selected_id is not None
            else ""
        )
        font_size = max(8.0, 9.0 * scale)
        self._graph_hit_nodes = []
        for key, node in self._graph_nodes.items():
            if key not in self._graph_layout:
                continue
            x, y = node_xy(key)
            selected = key == selected_key
            ghost = bool(node.get("ghost"))
            node_radius = (
                max(4.0, (5.2 if selected else 3.7) * scale)
            )
            if selected:
                cr.set_source_rgba(
                    ar / 255.0, ag / 255.0, ab / 255.0, 0.26 * opacity
                )
                cr.arc(
                    x, y, node_radius + 3.2, 0.0, math.tau
                )
                cr.fill()
            if ghost:
                cr.set_source_rgba(
                    fr / 255.0, fg / 255.0, fb / 255.0, 0.62 * opacity
                )
                cr.set_line_width(1.4)
                cr.arc(x, y, node_radius, 0.0, math.tau)
                cr.stroke()
            else:
                cr.set_source_rgba(
                    ar / 255.0,
                    ag / 255.0,
                    ab / 255.0,
                    (0.96 if selected else 0.80) * opacity,
                )
                cr.arc(x, y, node_radius, 0.0, math.tau)
                cr.fill()
            label = str(node.get("label") or "Untitled")
            if len(label) > 24:
                label = label[:22] + ".."
            cr.select_font_face(
                "JetBrainsMono Nerd Font Mono",
                cairo.FONT_SLANT_NORMAL,
                cairo.FONT_WEIGHT_NORMAL,
            )
            cr.set_font_size(font_size)
            extents = cr.text_extents(label)
            if selected:
                cr.set_source_rgba(
                    ar / 255.0, ag / 255.0, ab / 255.0, 0.96 * opacity
                )
            else:
                cr.set_source_rgba(
                    fr / 255.0, fg / 255.0, fb / 255.0, 0.66 * opacity
                )
            cr.move_to(
                x - extents.width / 2.0,
                y + node_radius + font_size + 2.0,
            )
            cr.show_text(label)
            self._graph_hit_nodes.append(
                (key, x, y, max(10.0, node_radius + 8.0))
            )
        return False

    def _on_graph_click(self, _widget, event):
        if event.button != 1:
            return False
        best = None
        for key, x, y, radius in self._graph_hit_nodes:
            distance = math.hypot(event.x - x, event.y - y)
            if distance <= max(radius, 12.0) and (
                best is None or distance < best[0]
            ):
                best = (distance, key)
        if best is None:
            return False
        key = best[1]
        if key.startswith("ghost:"):
            label = str(
                self._graph_nodes.get(key, {}).get("label") or "Untitled"
            )
            if self._dirty:
                self._flush_save()
            new_id = self.app.add_note(title=label)
            self.search_text = ""
            self.search_entry.set_text("")
            self.selected_id = new_id
            self._render_all()
            GLib.timeout_add(140, self._focus_body)
        else:
            try:
                note_id = int(key.split(":", 1)[1])
            except (ValueError, IndexError):
                return False
            self.selected_id = note_id
            self._render_all()
        return True

    def destroy(self):
        if self._save_timer_id is not None:
            try:
                GLib.source_remove(self._save_timer_id)
            except Exception:
                pass
            self._save_timer_id = None
        if self._dirty:
            self._dirty = False
            self.app.save_notes_now()
        self.window.destroy()


class ClockCard(CardCustomizationMixin):
    CARD_WIDTH_EXTRA = 50

    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
        self.size = self._configured_size()
        self.resizing = False
        self.resize_start_size = self.size
        self.resize_start_pointer = (0.0, 0.0)
        self.canvas_width, self.canvas_height = self._canvas_dimensions(
            self.size
        )
        self._syncing_menu = False
        self.menu_scales = {}
        self.menu_values = {}
        self.menu_switches = {}
        self.menu_color_buttons = {}
        self.menu_numeral_buttons = {}
        self.menu_zone_buttons = {}
        self.menu_layout_buttons = {}
        self.menu_window = None
        self._geometry_refresh_timer_id = None
        self._timer_id = None
        self.window = create_layer_window(
            monitor,
            "omarchy-clock-widget",
            self._window_width(self.canvas_width),
            {
                GtkLayerShell.Edge.TOP: True,
                GtkLayerShell.Edge.LEFT: True,
            },
            {
                GtkLayerShell.Edge.TOP: app.config["margins"]["top"],
                GtkLayerShell.Edge.LEFT: app.config["margins"]["left"],
            },
        )
        self.frame = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=6
        )
        self.frame.get_style_context().add_class("card")
        self.bind_card_frame("clock", self.frame)
        header = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=4
        )
        self.header = header
        title = make_label("CLOCK", "title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        self.menu_button = Gtk.Button()
        self.menu_button.set_relief(Gtk.ReliefStyle.NONE)
        self.menu_button.set_can_focus(False)
        self.menu_button.set_focus_on_click(False)
        self.menu_button.set_tooltip_text("Clock settings")
        self.menu_button.get_style_context().add_class("update-btn")
        self.menu_button.add(
            Gtk.Image.new_from_icon_name(
                "emblem-system-symbolic", Gtk.IconSize.BUTTON
            )
        )
        self.menu_button.connect("clicked", self._on_menu_clicked)
        header.pack_end(self.menu_button, False, False, 0)
        self.frame.pack_start(header, False, False, 0)
        self.canvas = Gtk.DrawingArea()
        self.canvas.set_size_request(
            self.canvas_width, self.canvas_height
        )
        self.canvas.set_halign(Gtk.Align.CENTER)
        self.canvas.connect("draw", self._on_draw)
        self.frame.pack_start(self.canvas, False, False, 0)
        self.overlay = Gtk.Overlay()
        self.overlay.add(self.frame)
        self.resize_handle = Gtk.Button()
        self.resize_handle.set_relief(Gtk.ReliefStyle.NONE)
        self.resize_handle.set_can_focus(False)
        self.resize_handle.set_focus_on_click(False)
        self.resize_handle.set_size_request(30, 30)
        self.resize_handle.set_halign(Gtk.Align.END)
        self.resize_handle.set_valign(Gtk.Align.END)
        self.resize_handle.set_tooltip_text("Drag to resize")
        self.resize_handle.get_style_context().add_class(
            "card-resize-handle"
        )
        self.resize_handle.connect(
            "pressed", self._on_clock_resize_pressed
        )
        self.resize_handle.connect(
            "button-release-event",
            self._on_clock_resize_release_event,
        )
        self.overlay.add_overlay(self.resize_handle)
        self.window.add(self.overlay)
        self.window.show_all()
        self.apply_config()
        GLib.timeout_add(120, self._apply_clock_resize_cursor)
        self._timer_id = GLib.timeout_add(100, self._on_clock_tick)

    def apply_card_customization(self):
        self._apply_shared_visibility()
        self.window.queue_resize()
        self._schedule_geometry_refresh()
        self.canvas.queue_draw()

    def _apply_clock_resize_cursor(self):
        try:
            cursor = Gdk.Cursor.new_from_name(
                self.resize_handle.get_display(), "nwse-resize"
            )
            self.resize_handle.get_window().set_cursor(cursor)
        except Exception:
            pass
        return False

    def _on_clock_resize_pressed(self, _button):
        owner = getattr(self, "_bubble_owner", None)
        if owner is None:
            return
        field, bubble = owner
        if bubble.get("dragging") or bubble.get("resizing"):
            return
        cursor = hyprland_cursor_pos()
        if cursor is None:
            return
        self.resizing = True
        self.resize_start_size = self.size
        self.resize_start_pointer = (float(cursor[0]), float(cursor[1]))
        bubble["resizing"] = True
        bubble["vx"] = 0.0
        bubble["vy"] = 0.0
        field._start_button_monitor()
        field.wake()
        self.app.ensure_animation()
        LOGGER.info(
            "Clock resize started %dpx at %s",
            self.size,
            self.resize_start_pointer,
        )

    def _on_clock_resize_release_event(self, _button, event):
        if event.button != 1:
            return False
        owner = getattr(self, "_bubble_owner", None)
        if owner is None:
            return False
        field, bubble = owner
        if field.button_devices:
            return False
        if bubble.get("resizing"):
            field._finish_resize(bubble)
            field.wake()
            self.app.ensure_animation()
        return False

    def resize_motion(self, pointer_x, pointer_y):
        if not self.resizing:
            return
        start_x, start_y = self.resize_start_pointer
        dx = float(pointer_x) - start_x
        dy = float(pointer_y) - start_y
        delta = round((dx + dy) / 2.0)
        size = min(
            CLOCK_MAX_SIZE,
            max(CLOCK_MIN_SIZE, int(self.resize_start_size + delta)),
        )
        if size != self.size:
            self.app.apply_clock_option("clock_size", size)

    def finish_resize(self):
        if not self.resizing:
            return
        self.resizing = False
        self.app._save_config_now()
        self.app.refresh_bubble_geometry()
        LOGGER.info("Clock resize finished %dpx", self.size)

    def _configured_size(self):
        try:
            value = float(
                self.app.config.get("clock_size", CLOCK_DEFAULT_SIZE)
            )
        except (TypeError, ValueError):
            value = CLOCK_DEFAULT_SIZE
        return int(
            round(min(CLOCK_MAX_SIZE, max(CLOCK_MIN_SIZE, value)))
        )

    def _zone_mode(self):
        value = str(
            self.app.config.get("clock_zone_mode", "local")
        )
        if value not in CLOCK_ZONE_VALUES:
            value = "local"
        return value

    def _clock_layout(self):
        value = str(
            self.app.config.get("clock_layout", "horizontal")
        )
        if value not in CLOCK_LAYOUT_VALUES:
            value = "horizontal"
        return value

    def _show_labels(self):
        return bool(self.app.config.get("clock_show_labels", True))

    def _show_date(self):
        return bool(self.app.config.get("clock_show_date", False))

    def _show_face_fill(self):
        return bool(self.app.config.get("clock_face_fill", True))

    def _text_extra(self):
        extra = 0
        if self._show_labels():
            extra += CLOCK_LABEL_BAND
        if self._show_date():
            extra += CLOCK_DATE_BAND
        return extra

    def _dual_gap(self, size):
        return max(14, int(round(size * 0.07)))

    def _canvas_dimensions(self, size=None):
        if size is None:
            size = self._configured_size()
        extra = self._text_extra()
        if self._zone_mode() == "both":
            gap = self._dual_gap(size)
            if self._clock_layout() == "vertical":
                return size, 2 * (size + extra) + gap
            return 2 * size + gap, size + extra
        return size, size + extra

    def _window_width(self, canvas_width):
        return int(canvas_width) + self.CARD_WIDTH_EXTRA

    def _widget_opacity(self):
        try:
            value = float(
                self.app.config.get("clock_widget_opacity", 1.0)
            )
        except (TypeError, ValueError):
            value = 1.0
        return min(1.0, max(0.1, value))

    def _color_rgb(self):
        value = str(self.app.config.get("clock_color", "theme"))
        if value not in CLOCK_COLOR_VALUES or value == "theme":
            value = self.app.colors.get("accent", "#7daea3")
        return _hex_to_rgb(value)

    def _numeral_style(self):
        value = str(
            self.app.config.get("clock_numerals", "arabic")
        )
        if value not in CLOCK_NUMERAL_VALUES:
            value = "arabic"
        return value

    def _show_ticks(self):
        return bool(self.app.config.get("clock_show_ticks", True))

    def _show_seconds(self):
        return bool(self.app.config.get("clock_show_seconds", True))

    def _smooth_seconds(self):
        return bool(
            self.app.config.get("clock_smooth_seconds", True)
        )

    def _local_now(self):
        if CLOCK_LOCAL_TZ is not None:
            return datetime.datetime.now(CLOCK_LOCAL_TZ)
        fallback = datetime.timezone(datetime.timedelta(hours=9))
        return datetime.datetime.now(fallback)

    def _toronto_now(self):
        if CLOCK_TORONTO_TZ is not None:
            return datetime.datetime.now(CLOCK_TORONTO_TZ)
        fallback = datetime.timezone(datetime.timedelta(hours=-5))
        return datetime.datetime.now(fallback)

    def _active_views(self):
        local_now = self._local_now()
        mode = self._zone_mode()
        if mode == "both":
            return [
                ("LOCAL", local_now),
                ("TORONTO", self._toronto_now()),
            ]
        if mode == "toronto":
            return [("TORONTO", self._toronto_now())]
        return [("LOCAL", local_now)]

    def _apply_widget_opacity(self):
        try:
            self.frame.set_opacity(self._widget_opacity())
        except Exception:
            LOGGER.exception("Could not apply clock widget opacity")

    def apply_config(self):
        size = self._configured_size()
        canvas_width, canvas_height = self._canvas_dimensions(size)
        if (
            canvas_width != self.canvas_width
            or canvas_height != self.canvas_height
        ):
            self.canvas_width = canvas_width
            self.canvas_height = canvas_height
            self.canvas.set_size_request(
                canvas_width, canvas_height
            )
            self.window.set_size_request(
                self._window_width(canvas_width), -1
            )
            self.window.queue_resize()
            self._schedule_geometry_refresh()
        self.size = size
        self._apply_widget_opacity()
        self.canvas.queue_draw()

    def _schedule_geometry_refresh(self):
        if self._geometry_refresh_timer_id is not None:
            return
        self._geometry_refresh_timer_id = GLib.timeout_add(
            80, self._refresh_geometry
        )

    def _refresh_geometry(self):
        self._geometry_refresh_timer_id = None
        try:
            self.app.refresh_bubble_geometry()
        except Exception:
            LOGGER.exception("Could not refresh clock geometry")
        return False

    def _on_clock_tick(self):
        try:
            visible = self.window.get_visible()
        except Exception:
            return True
        owner = getattr(self, "_bubble_owner", None)
        monitor_visible = (
            owner[0].monitor_visible if owner is not None else True
        )
        if (
            visible
            and monitor_visible
            and self.app.any_desktop_visible
            and self.app._widget_visible("clock")
        ):
            self.canvas.queue_draw()
        return True

    def _on_menu_clicked(self, button=None):
        if self.menu_window is None:
            self.app._close_matrix_menus()
            self.app._close_clock_menus()
            self.app._close_widget_custom_panels()
            self._build_menu()
            self.app.close_control_options()
            anchor = self.app._card_gear_anchor(
                self.monitor, "clock", button
            )
            self.app._set_menu_anchor(
                self.menu_window, self.monitor, anchor
            )
            self.menu_window.show_all()
            return
        if self.menu_window.get_visible():
            self.menu_window.hide()
        else:
            self.app._close_matrix_menus()
            self.app._close_clock_menus()
            self.app._close_widget_custom_panels()
            self.app.close_control_options()
            self.sync_menu_controls()
            anchor = self.app._card_gear_anchor(
                self.monitor, "clock", button
            )
            self.app._set_menu_anchor(
                self.menu_window, self.monitor, anchor
            )
            self.menu_window.show_all()

    def _on_menu_close(self, _button):
        self.close_menu()

    def close_menu(self):
        if (
            self.menu_window is not None
            and self.menu_window.get_visible()
        ):
            self.menu_window.hide()

    def _on_menu_option_changed(self, scale, key: str):
        if self._syncing_menu:
            return
        try:
            value = float(scale.get_value())
        except (TypeError, ValueError):
            return
        self.app.apply_clock_option(key, value)

    def _on_menu_color_clicked(self, _button, color_value: str):
        if self._syncing_menu:
            return
        self.app.apply_clock_option("clock_color", color_value)

    def _on_menu_numeral_clicked(self, _button, numeral_value: str):
        if self._syncing_menu:
            return
        self.app.apply_clock_option("clock_numerals", numeral_value)

    def _on_menu_zone_clicked(self, _button, zone_value: str):
        if self._syncing_menu:
            return
        self.app.apply_clock_option("clock_zone_mode", zone_value)

    def _on_menu_layout_clicked(self, _button, layout_value: str):
        if self._syncing_menu:
            return
        self.app.apply_clock_option("clock_layout", layout_value)

    def _on_menu_switch_changed(self, switch, _pspec, key: str):
        if self._syncing_menu:
            return
        self.app.apply_clock_option(key, bool(switch.get_active()))

    def sync_menu_controls(self):
        if self.menu_window is None:
            return
        self._syncing_menu = True
        try:
            for key, scale in self.menu_scales.items():
                definition = CLOCK_OPTION_MAP.get(key)
                default = float(
                    DEFAULT_CONFIG.get(
                        key,
                        definition[2] if definition is not None else 0.0,
                    )
                )
                try:
                    value = float(self.app.config.get(key, default))
                except (TypeError, ValueError):
                    value = default
                scale.set_value(value)
                label = self.menu_values.get(key)
                if label is not None:
                    label.set_text(
                        self.app._format_clock_option_value(key, value)
                    )
            current_color = str(
                self.app.config.get("clock_color", "theme")
            )
            for color_value, button in self.menu_color_buttons.items():
                context = button.get_style_context()
                if color_value == current_color:
                    context.add_class("active")
                else:
                    context.remove_class("active")
            current_zone = self._zone_mode()
            for zone_value, button in self.menu_zone_buttons.items():
                context = button.get_style_context()
                if zone_value == current_zone:
                    context.add_class("active")
                else:
                    context.remove_class("active")
            current_layout = self._clock_layout()
            for layout_value, button in self.menu_layout_buttons.items():
                context = button.get_style_context()
                if layout_value == current_layout:
                    context.add_class("active")
                else:
                    context.remove_class("active")
                button.set_sensitive(current_zone == "both")
            current_numeral = self._numeral_style()
            for numeral_value, button in self.menu_numeral_buttons.items():
                context = button.get_style_context()
                if numeral_value == current_numeral:
                    context.add_class("active")
                else:
                    context.remove_class("active")
            for key, switch in self.menu_switches.items():
                switch.set_active(
                    bool(
                        self.app.config.get(
                            key, DEFAULT_CONFIG.get(key, True)
                        )
                    )
                )
            smooth = self.menu_switches.get("clock_smooth_seconds")
            if smooth is not None:
                smooth.set_sensitive(self._show_seconds())
            shared = getattr(self, "shared_controls", None)
            if shared is not None:
                self.app._sync_custom_controls_safely(shared)
        finally:
            self._syncing_menu = False

    def _build_menu(self):
        window = create_top_center_window(
            self.monitor, "omarchy-clock-options", 390, 86
        )
        GtkLayerShell.set_keyboard_mode(
            window, GtkLayerShell.KeyboardMode.ON_DEMAND
        )
        window.set_accept_focus(True)
        menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        menu.get_style_context().add_class("options-panel")
        header = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=8
        )
        title = make_label("ANALOG CLOCK", "options-title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        close = Gtk.Button(label="Close")
        close.set_relief(Gtk.ReliefStyle.NONE)
        close.set_can_focus(False)
        close.set_focus_on_click(False)
        close.get_style_context().add_class("option-close")
        close.connect("clicked", self._on_menu_close)
        header.pack_end(close, False, False, 0)
        menu.pack_start(header, False, False, 0)
        menu.pack_start(
            make_label("TIME ZONES", "options-section"),
            False,
            False,
            0,
        )
        zone_row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=6
        )
        zone_label = make_label("Time zones", "option-label")
        zone_label.set_hexpand(True)
        zone_row.pack_start(zone_label, True, True, 0)
        for zone_value, zone_text in CLOCK_ZONE_OPTIONS:
            button = Gtk.Button(label=zone_text)
            button.set_relief(Gtk.ReliefStyle.NONE)
            button.set_can_focus(False)
            button.set_focus_on_click(False)
            button.get_style_context().add_class("range-btn")
            button.connect(
                "clicked",
                self._on_menu_zone_clicked,
                zone_value,
            )
            zone_row.pack_start(button, False, False, 0)
            self.menu_zone_buttons[zone_value] = button
        menu.pack_start(zone_row, False, False, 0)
        layout_row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=6
        )
        layout_label = make_label("Layout", "option-label")
        layout_label.set_hexpand(True)
        layout_row.pack_start(layout_label, True, True, 0)
        for layout_value, layout_text in CLOCK_LAYOUT_OPTIONS:
            button = Gtk.Button(label=layout_text)
            button.set_relief(Gtk.ReliefStyle.NONE)
            button.set_can_focus(False)
            button.set_focus_on_click(False)
            button.get_style_context().add_class("range-btn")
            button.connect(
                "clicked",
                self._on_menu_layout_clicked,
                layout_value,
            )
            layout_row.pack_start(button, False, False, 0)
            self.menu_layout_buttons[layout_value] = button
        menu.pack_start(layout_row, False, False, 0)
        menu.pack_start(
            make_label("APPEARANCE", "options-section"),
            False,
            False,
            0,
        )
        color_row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=6
        )
        color_label = make_label("Color", "option-label")
        color_label.set_hexpand(True)
        color_row.pack_start(color_label, True, True, 0)
        for color_value, color_name, color_class in CLOCK_COLOR_OPTIONS:
            swatch = Gtk.Button()
            swatch.set_relief(Gtk.ReliefStyle.NONE)
            swatch.set_can_focus(False)
            swatch.set_focus_on_click(False)
            swatch.set_size_request(22, 22)
            swatch.set_tooltip_text(color_name)
            swatch.get_style_context().add_class("clock-swatch")
            swatch.get_style_context().add_class(color_class)
            swatch.connect(
                "clicked",
                self._on_menu_color_clicked,
                color_value,
            )
            color_row.pack_start(swatch, False, False, 0)
            self.menu_color_buttons[color_value] = swatch
        menu.pack_start(color_row, False, False, 0)
        for (
            option_key,
            label,
            lower,
            upper,
            step,
            digits,
            _unit,
        ) in CLOCK_OPTION_DEFS:
            row = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL, spacing=1
            )
            heading = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=8
            )
            name_label = make_label(label, "option-label")
            name_label.set_hexpand(True)
            value_label = make_label("", "option-value", xalign=1.0)
            heading.pack_start(name_label, True, True, 0)
            heading.pack_end(value_label, False, False, 0)
            value = float(
                self.app.config.get(
                    option_key, DEFAULT_CONFIG.get(option_key, lower)
                )
            )
            adjustment = Gtk.Adjustment(
                value=value,
                lower=lower,
                upper=upper,
                step_increment=step,
                page_increment=max(
                    step, (upper - lower) / 10.0
                ),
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
            scale.connect(
                "value-changed",
                self._on_menu_option_changed,
                option_key,
            )
            value_label.set_text(
                self.app._format_clock_option_value(
                    option_key, value
                )
            )
            row.pack_start(heading, False, False, 0)
            row.pack_start(scale, False, False, 0)
            menu.pack_start(row, False, False, 0)
            self.menu_scales[option_key] = scale
            self.menu_values[option_key] = value_label
        numeral_row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=6
        )
        numeral_label = make_label("Numerals", "option-label")
        numeral_label.set_hexpand(True)
        numeral_row.pack_start(numeral_label, True, True, 0)
        for numeral_value, numeral_text in CLOCK_NUMERAL_OPTIONS:
            button = Gtk.Button(label=numeral_text)
            button.set_relief(Gtk.ReliefStyle.NONE)
            button.set_can_focus(False)
            button.set_focus_on_click(False)
            button.get_style_context().add_class("range-btn")
            button.connect(
                "clicked",
                self._on_menu_numeral_clicked,
                numeral_value,
            )
            numeral_row.pack_start(button, False, False, 0)
            self.menu_numeral_buttons[numeral_value] = button
        menu.pack_start(numeral_row, False, False, 0)

        def add_switch_row(key, label_text):
            row = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=8
            )
            name_label = make_label(label_text, "option-label")
            name_label.set_hexpand(True)
            switch = Gtk.Switch()
            switch.set_active(
                bool(
                    self.app.config.get(
                        key, DEFAULT_CONFIG.get(key, True)
                    )
                )
            )
            switch.set_can_focus(False)
            switch.get_style_context().add_class("option-switch")
            switch.connect(
                "notify::active",
                self._on_menu_switch_changed,
                key,
            )
            row.pack_start(name_label, True, True, 0)
            row.pack_end(switch, False, False, 0)
            menu.pack_start(row, False, False, 0)
            self.menu_switches[key] = switch

        add_switch_row("clock_face_fill", "Dial fill")
        menu.pack_start(
            make_label("DISPLAY", "options-section"),
            False,
            False,
            0,
        )
        for key, label_text in (
            ("clock_show_labels", "Show time labels"),
            ("clock_show_date", "Show date"),
            ("clock_show_ticks", "Show tick marks"),
            ("clock_show_seconds", "Show second hand"),
            ("clock_smooth_seconds", "Smooth second hand"),
        ):
            add_switch_row(key, label_text)
        self.shared_controls = {
            "custom_scales": {},
            "custom_values": {},
            "custom_switches": {},
            "custom_choice_buttons": {},
            "custom_color_buttons": {},
        }
        shared_page = self.app._build_widget_custom_page(
            self.shared_controls,
            "clock",
            "Analog Clock",
            include_heading=False,
        )
        menu.pack_start(shared_page, False, False, 0)
        self.app.shared_card_controls["clock"] = self.shared_controls
        window.add(menu)
        window.show_all()
        window.hide()
        self.menu_window = window
        self.sync_menu_controls()

    def _on_draw(self, widget, cr):
        width = widget.get_allocated_width()
        height = widget.get_allocated_height()
        if width <= 1 or height <= 1:
            return False
        opacity = min(1.0, max(0.0, float(self.app.opacity)))
        foreground = _hex_to_rgb(
            self.app.colors.get("foreground", "#d4be98")
        )
        background = _hex_to_rgb(
            self.app.colors.get("background", "#282828")
        )
        red, green, blue = self._color_rgb()

        def set_color(rgb, alpha):
            cr.set_source_rgba(
                rgb[0] / 255.0,
                rgb[1] / 255.0,
                rgb[2] / 255.0,
                max(0.0, min(1.0, alpha * opacity)),
            )

        def draw_centered_text(
            text, x, y, font_size, rgb, alpha, bold=False
        ):
            cr.select_font_face(
                CLOCK_FONT_FAMILY,
                cairo.FONT_SLANT_NORMAL,
                cairo.FONT_WEIGHT_BOLD
                if bold
                else cairo.FONT_WEIGHT_NORMAL,
            )
            cr.set_font_size(font_size)
            extents = cr.text_extents(text)
            set_color(rgb, alpha)
            cr.move_to(
                x - extents.width / 2.0 - extents.x_bearing,
                y - extents.height / 2.0 - extents.y_bearing,
            )
            cr.show_text(text)

        def draw_dial(cx, cy, radius, moment):
            cr.new_path()
            if self._show_face_fill():
                cr.arc(cx, cy, radius, 0.0, math.tau)
                set_color(background, 0.45)
                cr.fill_preserve()
                set_color((red, green, blue), 0.38)
                cr.set_line_width(max(1.2, radius * 0.012))
                cr.stroke()
                cr.arc(cx, cy, radius * 0.93, 0.0, math.tau)
                set_color(foreground, 0.10)
                cr.set_line_width(1.0)
                cr.stroke()
            else:
                cr.arc(cx, cy, radius, 0.0, math.tau)
                set_color((red, green, blue), 0.32)
                cr.set_line_width(max(1.0, radius * 0.010))
                cr.stroke()

            if self._show_ticks():
                outer = radius * 0.95
                cr.set_line_cap(cairo.LINE_CAP_BUTT)
                for index in range(60):
                    major = index % 5 == 0
                    angle = index * math.tau / 60.0
                    inner = outer - (
                        radius * 0.10 if major else radius * 0.048
                    )
                    cr.set_line_width(
                        max(2.0, radius * 0.018)
                        if major
                        else max(1.0, radius * 0.007)
                    )
                    if major:
                        set_color((red, green, blue), 0.85)
                    else:
                        set_color(foreground, 0.34)
                    cr.move_to(
                        cx + math.sin(angle) * inner,
                        cy - math.cos(angle) * inner,
                    )
                    cr.line_to(
                        cx + math.sin(angle) * outer,
                        cy - math.cos(angle) * outer,
                    )
                    cr.stroke()

            numeral_style = self._numeral_style()
            if numeral_style != "none":
                cr.select_font_face(
                    CLOCK_FONT_FAMILY,
                    cairo.FONT_SLANT_NORMAL,
                    cairo.FONT_WEIGHT_BOLD,
                )
                if numeral_style == "roman":
                    labels = (
                        "I",
                        "II",
                        "III",
                        "IV",
                        "V",
                        "VI",
                        "VII",
                        "VIII",
                        "IX",
                        "X",
                        "XI",
                        "XII",
                    )
                    font_size = max(8.5, radius * 0.095)
                    numeral_radius = radius * 0.70
                else:
                    labels = tuple(
                        str(value) for value in range(1, 13)
                    )
                    font_size = max(11.0, radius * 0.17)
                    numeral_radius = radius * 0.72
                cr.set_font_size(font_size)
                set_color(foreground, 0.88)
                for number, label in enumerate(labels, start=1):
                    angle = number * math.tau / 12.0
                    x = cx + math.sin(angle) * numeral_radius
                    y = cy - math.cos(angle) * numeral_radius
                    extents = cr.text_extents(label)
                    cr.move_to(
                        x - extents.width / 2.0 - extents.x_bearing,
                        y - extents.height / 2.0 - extents.y_bearing,
                    )
                    cr.show_text(label)

            seconds = moment.second + moment.microsecond / 1000000.0
            minutes = moment.minute + seconds / 60.0
            hours = (moment.hour % 12) + minutes / 60.0
            hour_angle = hours / 12.0 * math.tau
            minute_angle = minutes / 60.0 * math.tau
            second_value = (
                seconds
                if self._smooth_seconds()
                else float(moment.second)
            )
            second_angle = second_value / 60.0 * math.tau

            def draw_hand(angle, length, tail, line_width, alpha, rgb):
                cr.set_line_cap(cairo.LINE_CAP_ROUND)
                cr.set_line_width(line_width)
                set_color(rgb, alpha)
                cr.move_to(
                    cx - math.sin(angle) * tail,
                    cy + math.cos(angle) * tail,
                )
                cr.line_to(
                    cx + math.sin(angle) * length,
                    cy - math.cos(angle) * length,
                )
                cr.stroke()

            draw_hand(
                hour_angle,
                radius * 0.48,
                0.0,
                max(4.0, radius * 0.055),
                0.95,
                (red, green, blue),
            )
            draw_hand(
                minute_angle,
                radius * 0.72,
                0.0,
                max(2.5, radius * 0.032),
                0.98,
                (red, green, blue),
            )
            if self._show_seconds():
                draw_hand(
                    second_angle,
                    radius * 0.83,
                    radius * 0.16,
                    max(1.2, radius * 0.011),
                    0.95,
                    (red, green, blue),
                )
            cr.arc(cx, cy, max(2.5, radius * 0.03), 0.0, math.tau)
            set_color((red, green, blue), 0.95)
            cr.fill()

        views = self._active_views()
        size = self.size
        extra = self._text_extra()
        gap = self._dual_gap(size)
        stacked = (
            len(views) == 2 and self._clock_layout() == "vertical"
        )
        offset_x = (width - self.canvas_width) / 2.0
        offset_y = (height - self.canvas_height) / 2.0
        radius = max(12.0, size / 2.0 - max(2.0, size * 0.015))
        label_font_size = max(10.0, min(14.0, size * 0.055))
        date_font_size = max(8.0, min(10.5, size * 0.04))
        for index, (label, moment) in enumerate(views):
            if len(views) == 1:
                cell_x = 0.0
                cell_y = 0.0
            elif stacked:
                cell_x = 0.0
                cell_y = index * (size + extra + gap)
            else:
                cell_x = index * (size + gap)
                cell_y = 0.0
            cx = offset_x + cell_x + size / 2.0
            cy = offset_y + cell_y + size / 2.0
            draw_dial(cx, cy, radius, moment)
            text_extra = 0.0
            if self._show_labels():
                draw_centered_text(
                    label,
                    cx,
                    offset_y + cell_y + size + CLOCK_LABEL_BAND / 2.0,
                    label_font_size,
                    (red, green, blue),
                    0.85,
                    bold=True,
                )
                text_extra = CLOCK_LABEL_BAND
            if self._show_date():
                date_text = moment.strftime("%a %d %b").upper()
                draw_centered_text(
                    date_text,
                    cx,
                    offset_y
                    + cell_y
                    + size
                    + text_extra
                    + CLOCK_DATE_BAND / 2.0,
                    date_font_size,
                    foreground,
                    0.55,
                )
        return False

    def destroy(self):
        if self._timer_id is not None:
            try:
                GLib.source_remove(self._timer_id)
            except Exception:
                pass
            self._timer_id = None
        if self._geometry_refresh_timer_id is not None:
            try:
                GLib.source_remove(
                    self._geometry_refresh_timer_id
                )
            except Exception:
                pass
            self._geometry_refresh_timer_id = None
        if self.menu_window is not None:
            self.menu_window.destroy()
            self.menu_window = None
        self.window.destroy()


class MatrixCard(CardCustomizationMixin):
    CHARSET = MATRIX_CHARSET
    FONT_FAMILY = MATRIX_FONT_FAMILY

    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
        try:
            width = float(
                app.config.get("matrix_width", MATRIX_DEFAULT_WIDTH)
            )
            height = float(
                app.config.get("matrix_height", MATRIX_DEFAULT_HEIGHT)
            )
        except (TypeError, ValueError):
            width = float(MATRIX_DEFAULT_WIDTH)
            height = float(MATRIX_DEFAULT_HEIGHT)
        self.width, self.height = self._clamp_size(width, height)
        self.columns = []
        self.columns_count = 0
        self.rows_count = 0
        self.cell_width = 0
        self.cell_height = 0
        self.resizing = False
        self.resize_start_width = self.width
        self.resize_start_height = self.height
        self.resize_start_pointer = (0.0, 0.0)
        self._syncing_menu = False
        self.menu_scales = {}
        self.menu_values = {}
        self.menu_color_buttons = {}
        self.menu_popover = None
        self.window = create_layer_window(
            monitor,
            "omarchy-matrix-widget",
            self.width,
            {
                GtkLayerShell.Edge.TOP: True,
                GtkLayerShell.Edge.LEFT: True,
            },
            {
                GtkLayerShell.Edge.TOP: app.config["margins"]["top"],
                GtkLayerShell.Edge.LEFT: app.config["margins"]["left"],
            },
        )
        self.window.set_size_request(self.width, self.height)

        self.overlay = Gtk.Overlay()
        self.frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.frame.get_style_context().add_class("matrix-card")
        self.bind_card_frame("matrix", self.frame)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.header = header
        title = make_label("MATRIX", "title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        header.pack_end(
            make_update_button(
                lambda: self.app.refresh_widget("matrix"),
                "Restart matrix rain",
            ),
            False,
            False,
            0,
        )
        self.menu_button = Gtk.Button()
        self.menu_button.set_relief(Gtk.ReliefStyle.NONE)
        self.menu_button.set_can_focus(False)
        self.menu_button.set_focus_on_click(False)
        self.menu_button.set_tooltip_text("Matrix settings")
        self.menu_button.get_style_context().add_class("update-btn")
        self.menu_button.add(
            Gtk.Image.new_from_icon_name(
                "emblem-system-symbolic", Gtk.IconSize.BUTTON
            )
        )
        self.menu_button.connect("clicked", self._on_menu_clicked)
        header.pack_end(self.menu_button, False, False, 0)
        self.frame.pack_start(header, False, False, 0)
        self.canvas = Gtk.DrawingArea()
        self.canvas.set_hexpand(True)
        self.canvas.set_vexpand(True)
        self.canvas.set_size_request(120, 64)
        self.canvas.connect("draw", self._on_draw)
        self.frame.pack_start(self.canvas, True, True, 0)
        self.overlay.add(self.frame)

        self.resize_handle = Gtk.Button()
        self.resize_handle.set_relief(Gtk.ReliefStyle.NONE)
        self.resize_handle.set_can_focus(False)
        self.resize_handle.set_focus_on_click(False)
        self.resize_handle.set_size_request(30, 30)
        self.resize_handle.set_halign(Gtk.Align.END)
        self.resize_handle.set_valign(Gtk.Align.END)
        self.resize_handle.set_tooltip_text("Drag to resize")
        self.resize_handle.get_style_context().add_class(
            "matrix-resize-handle"
        )
        self.resize_handle.connect(
            "pressed", self._on_resize_button_pressed
        )
        self.resize_handle.connect(
            "button-release-event", self._on_resize_release_event
        )
        self.overlay.add_overlay(self.resize_handle)
        self.window.add(self.overlay)
        self.window.show_all()
        self.window.set_size_request(self.width, self.height)
        self._set_resize_cursor()
        self.apply_widget_opacity()

    def apply_card_customization(self):
        self._apply_shared_visibility()
        self._schedule_card_geometry_refresh()
        self.canvas.queue_draw()

    def _set_resize_cursor(self):
        try:
            cursor = Gdk.Cursor.new_from_name(
                self.resize_handle.get_display(), "nwse-resize"
            )
            self.resize_handle.get_window().set_cursor(cursor)
        except Exception:
            pass

    def _clamp_size(self, width, height):
        owner = getattr(self, "_bubble_owner", None)
        if owner is not None:
            field = owner[0]
            max_width = int(field.width - 2.0 * field.side_inset)
            max_height = int(
                field.height - field.top_inset - field.bottom_inset
            )
        else:
            geometry = self.monitor.get_geometry()
            max_width = int(geometry.width - 20)
            max_height = int(geometry.height - 46)
        max_width = max(1, max_width)
        max_height = max(1, max_height)
        min_width = min(MATRIX_MIN_WIDTH, max_width)
        min_height = min(MATRIX_MIN_HEIGHT, max_height)
        return (
            int(min(max_width, max(min_width, float(width)))),
            int(min(max_height, max(min_height, float(height)))),
        )

    def bubble_size(self):
        return self.width, self.height

    def _font_size(self):
        try:
            return round(
                float(
                    self.app.config.get("matrix_glyph_size", 13.0)
                ),
                1,
            )
        except (TypeError, ValueError):
            return 13.0

    def _cell_width(self):
        return max(8.0, self._font_size() + 1.0)

    def _cell_height(self):
        return max(10.0, self._font_size() + 3.0)

    def _density(self):
        try:
            value = float(self.app.config.get("matrix_density", 0.65))
        except (TypeError, ValueError):
            value = 0.65
        return min(10.0, max(0.0, value))

    def _speed(self):
        try:
            value = float(self.app.config.get("matrix_speed", 1.0))
        except (TypeError, ValueError):
            value = 1.0
        return min(3.0, max(0.25, value))

    def _fade(self):
        try:
            value = float(self.app.config.get("matrix_fade", 0.65))
        except (TypeError, ValueError):
            value = 0.65
        return min(10.0, max(0.0, value))

    def _rain_opacity(self):
        try:
            value = float(self.app.config.get("matrix_opacity", 0.90))
        except (TypeError, ValueError):
            value = 0.90
        return self.app.opacity * min(10.0, max(0.0, value))

    def _randomness(self):
        try:
            value = float(
                self.app.config.get("matrix_randomness", 1.0)
            )
        except (TypeError, ValueError):
            value = 1.0
        return min(1.0, max(0.0, value))

    def _widget_opacity(self):
        try:
            value = float(
                self.app.config.get("matrix_widget_opacity", 1.0)
            )
        except (TypeError, ValueError):
            value = 1.0
        return min(1.0, max(0.1, value))

    def apply_widget_opacity(self):
        try:
            self.frame.set_opacity(self._widget_opacity())
        except Exception:
            LOGGER.exception("Could not apply matrix widget opacity")

    def apply_config(self):
        self.apply_widget_opacity()
        self.apply_density()
        self.canvas.queue_draw()

    def _color_rgb(self):
        value = str(self.app.config.get("matrix_color", "theme"))
        if value not in MATRIX_COLOR_VALUES or value == "theme":
            value = self.app.colors.get("accent", "#7daea3")
        return _hex_to_rgb(value)

    def config_changed(self, key: str):
        if key == "matrix_density":
            self.apply_density()
        elif key == "matrix_widget_opacity":
            self.apply_widget_opacity()
        self.canvas.queue_draw()

    def _on_menu_clicked(self, _button):
        if self.menu_popover is None:
            self.app._close_matrix_menus()
            self.app._close_clock_menus()
            self.app._close_widget_custom_panels()
            self._build_menu()
            self.app.close_control_options()
            self.menu_popover.popup()
            return
        if self.menu_popover.get_visible():
            self.menu_popover.popdown()
        else:
            self.app._close_matrix_menus()
            self.app._close_clock_menus()
            self.app._close_widget_custom_panels()
            self.app.close_control_options()
            self.sync_menu_controls()
            self.menu_popover.popup()

    def _on_menu_close(self, _button):
        if self.menu_popover is not None:
            self.menu_popover.popdown()

    def _on_menu_option_changed(self, scale, key: str):
        if self._syncing_menu:
            return
        try:
            value = float(scale.get_value())
        except (TypeError, ValueError):
            return
        self.app.apply_matrix_option(key, value)

    def _on_menu_color_clicked(self, _button, color_value: str):
        if self._syncing_menu:
            return
        self.app.apply_matrix_color(color_value)

    def sync_menu_controls(self):
        if self.menu_popover is None:
            return
        self._syncing_menu = True
        try:
            for key, scale in self.menu_scales.items():
                definition = MATRIX_OPTION_MAP.get(key)
                default = float(
                    DEFAULT_CONFIG.get(
                        key, definition[2] if definition is not None else 0.0
                    )
                )
                try:
                    value = float(self.app.config.get(key, default))
                except (TypeError, ValueError):
                    value = default
                scale.set_value(value)
                label = self.menu_values.get(key)
                if label is not None:
                    label.set_text(
                        self.app._format_matrix_option_value(key, value)
                    )
            current = str(self.app.config.get("matrix_color", "theme"))
            for color_value, button in self.menu_color_buttons.items():
                context = button.get_style_context()
                if color_value == current:
                    context.add_class("active")
                else:
                    context.remove_class("active")
            shared = getattr(self, "shared_controls", None)
            if shared is not None:
                self.app._sync_custom_controls_safely(shared)
        finally:
            self._syncing_menu = False

    def _build_menu(self):
        popover = Gtk.Popover()
        popover.set_relative_to(self.menu_button)
        popover.set_position(Gtk.PositionType.BOTTOM)
        popover.set_modal(False)
        popover.get_style_context().add_class("matrix-popover")
        menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        menu.set_size_request(350, -1)
        menu.get_style_context().add_class("matrix-menu")
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = make_label("MATRIX RAIN", "options-title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        close = Gtk.Button(label="Close")
        close.set_relief(Gtk.ReliefStyle.NONE)
        close.set_can_focus(False)
        close.set_focus_on_click(False)
        close.get_style_context().add_class("option-close")
        close.connect("clicked", self._on_menu_close)
        header.pack_end(close, False, False, 0)
        menu.pack_start(header, False, False, 0)
        menu.pack_start(
            make_label("CUSTOMIZE", "options-section"),
            False,
            False,
            0,
        )
        color_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        color_label = make_label("Color", "option-label")
        color_label.set_hexpand(True)
        color_row.pack_start(color_label, True, True, 0)
        for color_value, color_name, color_class in MATRIX_COLOR_OPTIONS:
            swatch = Gtk.Button()
            swatch.set_relief(Gtk.ReliefStyle.NONE)
            swatch.set_can_focus(False)
            swatch.set_focus_on_click(False)
            swatch.set_size_request(22, 22)
            swatch.set_tooltip_text(color_name)
            swatch.get_style_context().add_class("matrix-swatch")
            swatch.get_style_context().add_class(color_class)
            swatch.connect(
                "clicked",
                self._on_menu_color_clicked,
                color_value,
            )
            color_row.pack_start(swatch, False, False, 0)
            self.menu_color_buttons[color_value] = swatch
        menu.pack_start(color_row, False, False, 0)
        for (
            option_key,
            label,
            lower,
            upper,
            step,
            digits,
            _unit,
        ) in MATRIX_OPTION_DEFS:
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
                self.app.config.get(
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
            scale.connect(
                "value-changed",
                self._on_menu_option_changed,
                option_key,
            )
            value_label.set_text(
                self.app._format_matrix_option_value(option_key, value)
            )
            row.pack_start(heading, False, False, 0)
            row.pack_start(scale, False, False, 0)
            menu.pack_start(row, False, False, 0)
            self.menu_scales[option_key] = scale
            self.menu_values[option_key] = value_label
        self.shared_controls = {
            "custom_scales": {},
            "custom_values": {},
            "custom_switches": {},
            "custom_choice_buttons": {},
            "custom_color_buttons": {},
        }
        shared_page = self.app._build_widget_custom_page(
            self.shared_controls,
            "matrix",
            "Matrix Rain",
            include_heading=False,
        )
        menu.pack_start(shared_page, False, False, 0)
        self.app.shared_card_controls["matrix"] = self.shared_controls
        popover.add(menu)
        popover.show_all()
        self.menu_popover = popover
        self.sync_menu_controls()

    def set_size(self, width, height):
        width, height = self._clamp_size(width, height)
        self.width = width
        self.height = height
        self.window.set_size_request(width, height)
        self.window.queue_resize()
        owner = getattr(self, "_bubble_owner", None)
        if owner is not None:
            field, bubble = owner
            bubble["w"] = float(width)
            bubble["h"] = float(height)
            bubble["mass"] = max(1.0, (width * height) / 100000.0)
            x, y = field._clamp(bubble, bubble["x"], bubble["y"])
            bubble["x"] = x
            bubble["y"] = y
            field._apply(bubble, force=True)
        self.canvas.queue_draw()

    def _on_resize_button_pressed(self, _button):
        owner = getattr(self, "_bubble_owner", None)
        if owner is None:
            return
        field, bubble = owner
        if bubble.get("dragging") or bubble.get("resizing"):
            return
        cursor = hyprland_cursor_pos()
        if cursor is None:
            return
        self.resizing = True
        self.resize_start_width = self.width
        self.resize_start_height = self.height
        self.resize_start_pointer = (float(cursor[0]), float(cursor[1]))
        bubble["resizing"] = True
        bubble["vx"] = 0.0
        bubble["vy"] = 0.0
        field._start_button_monitor()
        field.wake()
        self.app.ensure_animation()
        LOGGER.info(
            "Matrix resize started %.0fx%.0f at %s",
            self.width,
            self.height,
            self.resize_start_pointer,
        )

    def _on_resize_release_event(self, _button, event):
        if event.button != 1:
            return False
        owner = getattr(self, "_bubble_owner", None)
        if owner is None:
            return False
        field, bubble = owner
        if field.button_devices:
            return False
        if bubble.get("resizing"):
            field._finish_resize(bubble)
            field.wake()
            self.app.ensure_animation()
        return False

    def resize_motion(self, pointer_x, pointer_y):
        if not self.resizing:
            return
        start_x, start_y = self.resize_start_pointer
        width = self.resize_start_width + (float(pointer_x) - start_x)
        height = self.resize_start_height + (float(pointer_y) - start_y)
        self.app.set_matrix_size(width, height)

    def finish_resize(self):
        if not self.resizing:
            return
        self.resizing = False
        self.app._save_config_now()
        LOGGER.info("Matrix resize finished %.0fx%.0f", self.width, self.height)

    def should_animate(self):
        if not self.app.any_desktop_visible:
            return False
        if not self.app._widget_visible("matrix"):
            return False
        try:
            if not self.window.get_visible():
                return False
        except Exception:
            return False
        owner = getattr(self, "_bubble_owner", None)
        if owner is not None and not owner[0].monitor_visible:
            return False
        return True

    def _trail_length(self, drop):
        scale = 0.45 + 0.85 * self._fade()
        return max(3, int(round(drop.get("base_trail", 12) * scale)))

    def _restart_drop(self, drop, initial: bool = False):
        rows = max(1, self.rows_count)
        randomness = self._randomness()
        drop["base_trail"] = max(
            3,
            int(
                round(
                    12.0
                    + random.uniform(-5.0, 10.0) * randomness
                )
            ),
        )
        if initial:
            drop["head"] = random.uniform(
                -float(self._trail_length(drop)), float(rows)
            )
        else:
            drop["head"] = random.uniform(-float(rows) * 0.5, 0.0)
        drop["speed"] = max(
            4.0,
            14.5 + random.uniform(-7.5, 7.5) * randomness,
        )
        drop["brightness"] = (
            1.0 - 0.45 * randomness * random.random()
        )
        drop["delay"] = 0.0
        drop["last_row"] = int(drop["head"])
        drop["chars"] = [
            random.choice(self.CHARSET) for _ in range(rows + 43)
        ]

    def _new_column(self):
        return {"threshold": random.random(), "drops": []}

    def apply_density(self):
        density = self._density()
        base = int(math.floor(density))
        fraction = density - base
        required_chars = max(1, self.rows_count) + 43
        for column in self.columns:
            threshold = float(column.get("threshold", 1.0))
            if density <= 1.0:
                count = 1 if threshold < density else 0
            else:
                count = base + (1 if threshold < fraction else 0)
            drops = column.setdefault("drops", [])
            while len(drops) > count:
                drops.pop()
            while len(drops) < count:
                drop = {}
                self._restart_drop(drop, initial=True)
                drops.append(drop)
            for drop in drops:
                missing = required_chars - len(drop["chars"])
                if missing > 0:
                    drop["chars"].extend(
                        random.choice(self.CHARSET) for _ in range(missing)
                    )
        self.canvas.queue_draw()

    def _ensure_columns(self, width, height):
        cell_width = self._cell_width()
        cell_height = self._cell_height()
        columns_count = max(1, int(width // cell_width))
        rows = max(1, int(height // cell_height))
        if (
            columns_count == self.columns_count
            and rows == self.rows_count
            and cell_width == self.cell_width
            and cell_height == self.cell_height
        ):
            return
        columns = []
        for index in range(columns_count):
            if index < len(self.columns):
                columns.append(self.columns[index])
            else:
                columns.append(self._new_column())
        self.columns = columns
        self.columns_count = columns_count
        self.rows_count = rows
        self.cell_width = cell_width
        self.cell_height = cell_height
        self.apply_density()

    def reset_rain(self):
        self.columns = []
        self.columns_count = 0
        self.rows_count = 0
        self.cell_width = 0
        self.cell_height = 0
        self.canvas.queue_draw()

    def tick(self, dt):
        width = self.canvas.get_allocated_width()
        height = self.canvas.get_allocated_height()
        if width <= 1 or height <= 1:
            return
        self._ensure_columns(width, height)
        speed_scale = self._speed()
        randomness = self._randomness()
        for column in self.columns:
            for drop in column.get("drops", []):
                if drop.get("delay", 0.0) > 0.0:
                    drop["delay"] = max(0.0, drop["delay"] - dt)
                    if drop["delay"] <= 0.0:
                        self._restart_drop(drop)
                    continue
                drop["head"] += drop["speed"] * dt * speed_scale
                row_index = int(drop["head"])
                if row_index != drop["last_row"]:
                    drop["last_row"] = row_index
                    if row_index >= 0 and drop["chars"]:
                        drop["chars"][
                            row_index % len(drop["chars"])
                        ] = random.choice(self.CHARSET)
                if (
                    drop["head"] - self._trail_length(drop)
                    > self.rows_count
                ):
                    delay = random.random() * 2.5 * randomness
                    if delay > 0.01:
                        drop["delay"] = delay
                        drop["head"] = -9999.0
                        drop["last_row"] = int(drop["head"])
                    else:
                        self._restart_drop(drop)
        self.canvas.queue_draw()

    def _on_draw(self, widget, cr):
        width = widget.get_allocated_width()
        height = widget.get_allocated_height()
        if width <= 1 or height <= 1:
            return False
        self._ensure_columns(width, height)
        red, green, blue = self._color_rgb()
        opacity = self._rain_opacity()
        font_size = self._font_size()
        cell_width = self.cell_width
        cell_height = self.cell_height
        fade_exponent = max(
            0.35, 1.5 - 0.8 * (self._fade() - 1.0)
        )
        cr.select_font_face(
            self.FONT_FAMILY,
            cairo.FONT_SLANT_NORMAL,
            cairo.FONT_WEIGHT_BOLD,
        )
        cr.set_font_size(font_size)
        rows = self.rows_count
        for column_index, column in enumerate(self.columns):
            drops = column.get("drops", [])
            if not drops:
                continue
            x = (
                column_index * cell_width
                + max(1, (cell_width - font_size) // 2)
            )
            for drop in drops:
                head = drop["head"]
                trail = max(1, self._trail_length(drop))
                chars = drop["chars"]
                brightness = float(drop.get("brightness", 1.0))
                if not chars:
                    continue
                row_start = max(0, int(math.floor(head - trail)) + 1)
                row_end = min(rows - 1, int(math.floor(head)))
                if row_start > row_end:
                    continue
                for row in range(row_start, row_end + 1):
                    distance = head - row
                    if distance < 0.0 or distance >= trail:
                        continue
                    if distance < 1.0:
                        mix = 0.78
                        render_red = red + (255 - red) * mix
                        render_green = green + (255 - green) * mix
                        render_blue = blue + (255 - blue) * mix
                        alpha = min(
                            1.0, 0.95 * opacity * brightness
                        )
                    else:
                        fade = max(0.0, 1.0 - distance / trail)
                        render_red = red
                        render_green = green
                        render_blue = blue
                        alpha = min(
                            1.0,
                            (
                                0.08 + 0.86 * (fade ** fade_exponent)
                            )
                            * opacity
                            * brightness,
                        )
                    cr.set_source_rgba(
                        render_red / 255.0,
                        render_green / 255.0,
                        render_blue / 255.0,
                        alpha,
                    )
                    cr.move_to(
                        x,
                        row * cell_height
                        + font_size
                        + max(1, (cell_height - font_size) // 2),
                    )
                    cr.show_text(chars[row % len(chars)])
        cr.set_source_rgba(
            red / 255.0,
            green / 255.0,
            blue / 255.0,
            min(1.0, 0.55 * opacity),
        )
        cr.set_line_width(1.2)
        for index in range(3):
            offset = index * 4
            cr.move_to(width - 9 - offset, height - 3)
            cr.line_to(width - 3, height - 9 - offset)
            cr.stroke()
        return False

    def destroy(self):
        if self.menu_popover is not None:
            self.menu_popover.popdown()
            self.menu_popover.destroy()
            self.menu_popover = None
        self.window.destroy()


class BatteryCard(CardCustomizationMixin):
    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
        self.data = None
        self._chart_points = []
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
        self.header = header
        title = make_label("BATTERY", "title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        history_tabs = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=4
        )
        self.history_buttons = {}
        for value, label, _title, _seconds in BATTERY_HISTORY_OPTIONS:
            button = Gtk.Button(label=label)
            button.set_relief(Gtk.ReliefStyle.NONE)
            button.set_can_focus(False)
            button.set_focus_on_click(False)
            button.set_tooltip_text(
                "Drain history: last " + _title.lower()
            )
            button.get_style_context().add_class("range-btn")
            button.connect(
                "clicked", self._on_history_clicked, value
            )
            history_tabs.pack_start(button, False, False, 0)
            self.history_buttons[value] = button
        header_right = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=4
        )
        header_right.pack_start(history_tabs, False, False, 0)
        header_right.pack_start(
            make_update_button(
                lambda: self.app.refresh_widget("battery"),
                "Update battery",
            ),
            False,
            False,
            0,
        )
        header_right.pack_start(
            make_gear_button(
                self._on_card_settings_clicked,
                "Battery settings",
            ),
            False,
            False,
            0,
        )
        header.pack_end(header_right, False, False, 0)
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

        self.chart_section = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=0
        )
        self.chart = Gtk.DrawingArea()
        self.chart.set_size_request(520, 58)
        self.chart.connect("draw", self._on_draw)
        self.chart_section.pack_start(self.chart, False, False, 0)
        self.history_label = make_label(
            "DRAIN HISTORY · LAST 5 MIN", "footer"
        )
        self.chart_section.pack_start(
            self.history_label, False, False, 0
        )
        main_box.pack_start(self.chart_section, False, False, 0)
        self.footer = make_label("", "footer")
        main_box.pack_start(self.footer, False, False, 0)

        self.setup_card_shell("battery", main_box, 600)

    def _history_interval(self):
        value = str(
            self.app.config.get(
                "battery_history_interval", BATTERY_HISTORY_DEFAULT
            )
        )
        if value not in BATTERY_HISTORY_MAP:
            value = BATTERY_HISTORY_DEFAULT
        return BATTERY_HISTORY_MAP[value]

    @staticmethod
    def _downsample(points, maximum=800):
        if len(points) <= maximum:
            return list(points)
        step = len(points) / float(maximum)
        sampled = [
            points[int(index * step)] for index in range(maximum)
        ]
        if points:
            sampled[-1] = points[-1]
        return sampled

    def _visible_history(self, data):
        interval = self._history_interval()
        seconds = float(interval[3])
        sampled_at = float(data.get("sampled_at") or time.time())
        cutoff = sampled_at - seconds
        points = []
        history = data.get("history") or []
        for entry in history:
            if (
                isinstance(entry, (list, tuple))
                and len(entry) >= 2
                and isinstance(entry[0], (int, float))
                and isinstance(entry[1], (int, float))
            ):
                stamp = float(entry[0])
                if stamp >= cutoff:
                    points.append((stamp, float(entry[1])))
        return points

    def _on_history_clicked(self, _button, value):
        self.app.apply_widget_custom_setting(
            self.widget_key, "battery_history_interval", value
        )

    def apply_widget_options(self, width, scale):
        current_interval = self._history_interval()[0]
        for value, button in self.history_buttons.items():
            context = button.get_style_context()
            if value == current_interval:
                context.add_class("active")
            else:
                context.remove_class("active")
        self.history_label.set_text(
            "DRAIN HISTORY · LAST " + self._history_interval()[2]
        )
        chart_height = max(28, int(round(58.0 * scale)))
        chart_width = max(160, int(round(width - 48.0 * scale)))
        self.chart.set_size_request(chart_width, chart_height)
        self.chart_section.set_visible(
            bool(self.app.config.get("battery_show_chart", True))
        )
        show_details = bool(
            self.app.config.get("battery_show_details", True)
        )
        for label in self.details.values():
            label.set_visible(show_details)
        self.chart.queue_draw()
        if isinstance(self.data, dict):
            self.update(self.data)

    @staticmethod
    def _fmt_value(value, digits=1, suffix=""):
        if isinstance(value, (int, float)):
            return f"{float(value):.{digits}f}{suffix}"
        return "--"

    def update(self, data: dict):
        self.data = data
        if not isinstance(data, dict) or not data.get("ok"):
            self._chart_points = []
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
        history_points = self._visible_history(data)
        self._chart_points = self._downsample(history_points)
        history_values = [value for _stamp, value in history_points]
        avg = (
            sum(history_values) / len(history_values)
            if history_values
            else None
        )
        low = min(history_values) if history_values else None
        high = max(history_values) if history_values else None
        self.history_label.set_text(
            "DRAIN HISTORY · LAST " + self._history_interval()[2]
        )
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
        accent = resolve_widget_accent(colors, self.app.config, "battery")
        fr, fg, fb = _hex_to_rgb(foreground)
        ar, ag, ab = _hex_to_rgb(accent)
        opacity = self.app.opacity
        scale = self._widget_map_value("widget_scale", 1.0)
        cr.set_line_width(1.0)
        for fraction in (0.25, 0.5, 0.75):
            cr.set_source_rgba(
                fr / 255.0, fg / 255.0, fb / 255.0, 0.10 * opacity
            )
            cr.move_to(0.0, height * fraction)
            cr.line_to(width, height * fraction)
            cr.stroke()
        points = self._chart_points if isinstance(data, dict) else []
        if len(points) < 2:
            cr.set_source_rgba(
                fr / 255.0, fg / 255.0, fb / 255.0, 0.55 * opacity
            )
            cr.select_font_face(
                "JetBrainsMono Nerd Font Mono",
                cairo.FONT_SLANT_NORMAL,
                cairo.FONT_WEIGHT_NORMAL,
            )
            cr.set_font_size(max(8.0, 10.0 * scale))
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

        if bool(self.app.config.get("battery_chart_fill", True)):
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
        cr.set_line_width(max(1.2, 1.8 * scale))
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.stroke()
        cr.arc(
            x_at(points[-1][0]),
            y_at(values[-1]),
            max(2.0, 2.5 * scale),
            0.0,
            math.tau,
        )
        cr.fill()
        return False

    def destroy(self):
        self.window.destroy()


class YouTubeCard(CardCustomizationMixin):
    QUALITY_OPTIONS = (
        ("best", "BEST"),
        ("1080", "1080P"),
        ("720", "720P"),
    )

    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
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
        self.header = header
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
        header.pack_end(
            make_gear_button(
                self._on_card_settings_clicked,
                "YouTube settings",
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
        self.options_row = options_row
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

        self.setup_card_shell("youtube", main_box, 600)
        self.update(self.app.youtube.data)

    def apply_widget_options(self, _width, _scale):
        self.options_row.set_visible(
            bool(self.app.config.get("youtube_show_options", True))
        )
        self.destination_label.set_visible(
            bool(
                self.app.config.get("youtube_show_destination", True)
            )
        )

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


def _widget_card_active(card, widget_key):
    if getattr(card, "_destroyed", False):
        return False
    try:
        if not card.window.get_visible():
            return False
        owner = getattr(card, "_bubble_owner", None)
        if owner is not None and not owner[0].monitor_visible:
            return False
        if not card.app.any_desktop_visible:
            return False
        return card.app._widget_visible(widget_key)
    except Exception:
        return False


class NetworkCard(CardCustomizationMixin):
    SAMPLE_SECONDS = 60.0

    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
        self.interface = ""
        self.interface_info = {}
        self.history = []
        self._prev_counters = None
        self._prev_sample_time = None
        self._last_info_refresh = 0.0
        self._sampled_at = None
        self._timer_id = None
        self._destroyed = False
        self.window = create_layer_window(
            monitor, "omarchy-network-widget", 470, {}, {}
        )
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        main_box.get_style_context().add_class("card")

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.header = header
        title = make_label("NETWORK", "title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        header.pack_end(
            make_update_button(
                lambda: self.app.refresh_widget("network"),
                "Update network traffic",
            ),
            False,
            False,
            0,
        )
        header.pack_end(
            make_gear_button(
                self._on_card_settings_clicked,
                "Network settings",
            ),
            False,
            False,
            0,
        )
        main_box.pack_start(header, False, False, 0)

        rates = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=36)
        down_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=0
        )
        down_box.pack_start(
            make_label("DOWNLOAD", "net-label"), False, False, 0
        )
        self.down_label = make_label("--", "net-rate")
        down_box.pack_start(self.down_label, False, False, 0)
        up_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        up_box.pack_start(
            make_label("UPLOAD", "net-label"), False, False, 0
        )
        self.up_label = make_label("--", "net-rate")
        self.up_label.get_style_context().add_class("net-rate-up")
        up_box.pack_start(self.up_label, False, False, 0)
        rates.pack_start(down_box, False, False, 0)
        rates.pack_start(up_box, False, False, 0)
        main_box.pack_start(rates, False, False, 0)

        self.interface_label = make_label(
            "Detecting network...", "net-interface"
        )
        self.interface_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.interface_label.set_max_width_chars(64)
        main_box.pack_start(self.interface_label, False, False, 0)

        self.chart = Gtk.DrawingArea()
        self.chart.set_size_request(422, 76)
        self.chart.connect("draw", self._on_draw)
        main_box.pack_start(self.chart, False, False, 0)

        self.footer = make_label("Collecting traffic...", "footer")
        main_box.pack_start(self.footer, False, False, 0)

        self.setup_card_shell("network", main_box, 470)
        self._sample()
        self._timer_id = GLib.timeout_add(1000, self._on_timer)

    @staticmethod
    def _fmt_rate(value):
        try:
            rate = max(0.0, float(value))
        except (TypeError, ValueError):
            return "--"
        units = ("B/s", "KB/s", "MB/s", "GB/s")
        index = 0
        while rate >= 1024.0 and index < len(units) - 1:
            rate /= 1024.0
            index += 1
        if index == 0:
            return f"{rate:.0f} {units[index]}"
        return f"{rate:.1f} {units[index]}"

    @staticmethod
    def _read_counters(interface):
        try:
            lines = Path("/proc/net/dev").read_text().splitlines()
        except OSError:
            return None
        for line in lines[2:]:
            if ":" not in line:
                continue
            name, payload = line.split(":", 1)
            if name.strip() != interface:
                continue
            fields = payload.split()
            if len(fields) < 10:
                return None
            try:
                return int(fields[0]), int(fields[8])
            except ValueError:
                return None
        return None

    @staticmethod
    def _detect_interface():
        try:
            lines = Path("/proc/net/route").read_text().splitlines()
        except OSError:
            lines = []
        for line in lines[1:]:
            fields = line.split()
            if (
                len(fields) >= 4
                and fields[1] == "00000000"
                and fields[0] != "lo"
            ):
                return fields[0]
        try:
            lines = Path("/proc/net/dev").read_text().splitlines()
        except OSError:
            return "lo"
        for line in lines[2:]:
            if ":" not in line:
                continue
            name = line.split(":", 1)[0].strip()
            if name and name != "lo":
                return name
        return "lo"

    @staticmethod
    def _collect_interface_info(interface):
        info = {
            "ip": "",
            "ssid": "",
            "signal": "",
            "wireless": Path(
                f"/sys/class/net/{interface}/wireless"
            ).exists(),
        }
        try:
            output = subprocess.check_output(
                ["ip", "-4", "-o", "addr", "show", "dev", interface],
                text=True,
                timeout=2,
                stderr=subprocess.DEVNULL,
            )
            for line in output.splitlines():
                tokens = line.split()
                if "inet" in tokens:
                    index = tokens.index("inet")
                    if index + 1 < len(tokens):
                        info["ip"] = tokens[index + 1].split("/")[0]
                    break
        except Exception:
            pass
        try:
            output = subprocess.check_output(
                ["iw", "dev", interface, "link"],
                text=True,
                timeout=2,
                stderr=subprocess.DEVNULL,
            )
            for line in output.splitlines():
                line = line.strip()
                if line.startswith("SSID:"):
                    info["ssid"] = line.split(":", 1)[1].strip()
                    info["wireless"] = True
                elif line.startswith("signal:"):
                    info["signal"] = line.split(":", 1)[1].strip()
                    info["wireless"] = True
        except Exception:
            pass
        return info

    def _update_display_text(self):
        info = self.interface_info
        show_wifi = bool(self.app.config.get("network_show_wifi", True))
        show_ip = bool(self.app.config.get("network_show_ip", True))
        parts = [self.interface or "Network"]
        if show_wifi:
            if info.get("ssid"):
                parts.append(info["ssid"])
                if info.get("signal"):
                    parts.append(info["signal"])
            elif info.get("wireless") is False:
                parts.append("Ethernet")
        self.interface_label.set_text(" · ".join(parts))
        footer_parts = []
        if show_ip and info.get("ip"):
            footer_parts.append(info["ip"])
        if self._sampled_at is not None:
            footer_parts.append(
                "Updated "
                + time.strftime(
                    "%H:%M:%S", time.localtime(self._sampled_at)
                )
            )
        self.footer.set_text(
            " · ".join(footer_parts) or "Sampling network traffic"
        )

    def _sample(self):
        interface = self._detect_interface()
        if interface != self.interface:
            self.interface = interface
            self.interface_info = self._collect_interface_info(interface)
            self._last_info_refresh = time.monotonic()
            self._prev_counters = None
            self._prev_sample_time = None
            self.history = []
        counters = self._read_counters(interface)
        now = time.monotonic()
        down = up = 0.0
        if (
            counters is not None
            and self._prev_counters is not None
            and self._prev_sample_time is not None
        ):
            elapsed = now - self._prev_sample_time
            if elapsed > 0.001:
                down_delta = counters[0] - self._prev_counters[0]
                up_delta = counters[1] - self._prev_counters[1]
                if down_delta >= 0:
                    down = down_delta / elapsed
                if up_delta >= 0:
                    up = up_delta / elapsed
        if counters is not None:
            self._prev_counters = counters
            self._prev_sample_time = now
        self.history.append((now, down, up))
        cutoff = now - self.SAMPLE_SECONDS
        self.history = [
            point for point in self.history if point[0] >= cutoff
        ]
        self.down_label.set_text(self._fmt_rate(down))
        self.up_label.set_text(self._fmt_rate(up))
        self._sampled_at = time.time()
        if now - self._last_info_refresh >= 30.0:
            self.interface_info = self._collect_interface_info(interface)
            self._last_info_refresh = now
        self._update_display_text()
        self.chart.queue_draw()

    def sample_now(self):
        self._sample()

    def _on_timer(self):
        if self._destroyed:
            return False
        if _widget_card_active(self, "network"):
            self._sample()
        else:
            self._prev_counters = None
            self._prev_sample_time = None
        return True

    def apply_widget_options(self, width, scale):
        chart_height = max(34, int(round(76.0 * scale)))
        chart_width = max(160, int(round(width - 48.0 * scale)))
        self.chart.set_size_request(chart_width, chart_height)
        self.chart.set_visible(
            bool(self.app.config.get("network_show_graph", True))
        )
        self._update_display_text()
        self.chart.queue_draw()

    def _on_draw(self, widget, cr):
        width = widget.get_allocated_width()
        height = widget.get_allocated_height()
        if width <= 4 or height <= 4:
            return False
        colors = self.app.colors or {}
        foreground = colors.get("foreground", "#d4be98")
        accent = resolve_widget_accent(colors, self.app.config, "network")
        color2 = colors.get("color2", "#a9b665")
        fr, fg, fb = _hex_to_rgb(foreground)
        ar, ag, ab = _hex_to_rgb(accent)
        ur, ug, ub = _hex_to_rgb(color2)
        opacity = self.app.opacity
        scale = self._widget_map_value("widget_scale", 1.0)
        cr.set_line_width(1.0)
        for fraction in (0.25, 0.5, 0.75):
            cr.set_source_rgba(
                fr / 255.0, fg / 255.0, fb / 255.0, 0.10 * opacity
            )
            cr.move_to(0.0, height * fraction)
            cr.line_to(width, height * fraction)
            cr.stroke()
        points = self.history
        if len(points) < 2:
            cr.set_source_rgba(
                fr / 255.0, fg / 255.0, fb / 255.0, 0.55 * opacity
            )
            cr.select_font_face(
                "JetBrainsMono Nerd Font Mono",
                cairo.FONT_SLANT_NORMAL,
                cairo.FONT_WEIGHT_NORMAL,
            )
            cr.set_font_size(max(8.0, 10.0 * scale))
            cr.move_to(4.0, height / 2.0 + 3.0)
            cr.show_text("Collecting traffic...")
            return False
        max_rate = max(
            max(point[1], point[2]) for point in points
        )
        if max_rate <= 0.0:
            max_rate = 1024.0
        time_start = points[0][0]
        time_end = points[-1][0]
        if time_end <= time_start:
            time_end = time_start + 1.0
        pad_top = 4.0
        pad_bottom = 4.0

        def x_at(stamp):
            return (
                (stamp - time_start) / (time_end - time_start)
            ) * (width - 2.0) + 1.0

        def y_at(value):
            return (
                height
                - pad_bottom
                - (value / max_rate)
                * (height - pad_top - pad_bottom)
            )

        cr.move_to(x_at(points[0][0]), y_at(points[0][1]))
        for stamp, down_value, _up_value in points[1:]:
            cr.line_to(x_at(stamp), y_at(down_value))
        cr.line_to(x_at(time_end), height)
        cr.line_to(x_at(time_start), height)
        cr.close_path()
        cr.set_source_rgba(
            ar / 255.0, ag / 255.0, ab / 255.0, 0.12 * opacity
        )
        cr.fill()

        for series_index, (red, green, blue) in (
            (1, (ar, ag, ab)),
            (2, (ur, ug, ub)),
        ):
            cr.move_to(
                x_at(points[0][0]), y_at(points[0][series_index])
            )
            for point in points[1:]:
                cr.line_to(
                    x_at(point[0]), y_at(point[series_index])
                )
            cr.set_source_rgba(
                red / 255.0,
                green / 255.0,
                blue / 255.0,
                0.95 * opacity,
            )
            cr.set_line_width(max(1.0, 1.7 * scale))
            cr.set_line_join(cairo.LINE_JOIN_ROUND)
            cr.stroke()
            last = points[-1]
            cr.arc(
                x_at(last[0]),
                y_at(last[series_index]),
                max(1.8, 2.3 * scale),
                0.0,
                math.tau,
            )
            cr.fill()
        return False

    def destroy(self):
        self._destroyed = True
        if self._timer_id is not None:
            try:
                GLib.source_remove(self._timer_id)
            except Exception:
                pass
            self._timer_id = None
        self.window.destroy()


class MediaCard(CardCustomizationMixin):
    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
        self.player = ""
        self._fetching = False
        self._destroyed = False
        self._timer_id = None
        self._current_album = ""
        self.window = create_layer_window(
            monitor, "omarchy-media-widget", 470, {}, {}
        )
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        main_box.get_style_context().add_class("card")

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.header = header
        title = make_label("MEDIA", "title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        header.pack_end(
            make_update_button(
                lambda: self.app.refresh_widget("media"),
                "Update media playback",
            ),
            False,
            False,
            0,
        )
        header.pack_end(
            make_gear_button(
                self._on_card_settings_clicked,
                "Media settings",
            ),
            False,
            False,
            0,
        )
        main_box.pack_start(header, False, False, 0)

        self.title_label = make_label("No active media", "media-title")
        self.title_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.title_label.set_max_width_chars(36)
        main_box.pack_start(self.title_label, False, False, 0)
        self.artist_label = make_label("", "media-artist")
        self.artist_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.artist_label.set_max_width_chars(36)
        main_box.pack_start(self.artist_label, False, False, 0)
        self.album_label = make_label("", "media-album")
        self.album_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.album_label.set_max_width_chars(36)
        main_box.pack_start(self.album_label, False, False, 0)
        self.status_label = make_label(
            "Waiting for a player", "media-status"
        )
        main_box.pack_start(self.status_label, False, False, 0)

        self.controls_row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=6
        )
        self.prev_button = self._make_control_button(
            "PREV", "previous", "Previous track"
        )
        self.play_button = self._make_control_button(
            "PLAY", "play-pause", "Play or pause"
        )
        self.next_button = self._make_control_button(
            "NEXT", "next", "Next track"
        )
        self.controls_row.pack_start(
            self.prev_button, False, False, 0
        )
        self.controls_row.pack_start(
            self.play_button, False, False, 0
        )
        self.controls_row.pack_start(
            self.next_button, False, False, 0
        )
        main_box.pack_start(self.controls_row, False, False, 0)

        self.progress_section = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=2
        )
        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.set_show_text(False)
        self.progress_bar.set_fraction(0.0)
        self.progress_bar.get_style_context().add_class(
            "media-progress"
        )
        self.progress_section.pack_start(
            self.progress_bar, False, False, 0
        )
        self.progress_label = make_label("", "media-status")
        self.progress_section.pack_start(
            self.progress_label, False, False, 0
        )
        main_box.pack_start(self.progress_section, False, False, 0)

        self.footer = make_label("No active media session", "footer")
        main_box.pack_start(self.footer, False, False, 0)

        self.setup_card_shell("media", main_box, 470)
        self._set_controls_sensitive(False)
        self._render_state({})
        self.request_refresh()
        self._timer_id = GLib.timeout_add(1000, self._on_timer)

    def _make_control_button(self, label, action, tooltip):
        button = Gtk.Button(label=label)
        button.set_relief(Gtk.ReliefStyle.NONE)
        button.set_can_focus(False)
        button.set_focus_on_click(False)
        button.set_tooltip_text(tooltip)
        button.get_style_context().add_class("range-btn")
        button.connect("clicked", self._on_control_clicked, action)
        return button

    def _set_controls_sensitive(self, enabled):
        for button in (
            self.prev_button,
            self.play_button,
            self.next_button,
        ):
            button.set_sensitive(bool(enabled))

    def _is_active(self):
        return _widget_card_active(self, "media")

    def _on_timer(self):
        if self._destroyed:
            return False
        if self._is_active():
            self.request_refresh()
        return True

    def apply_widget_options(self, _width, _scale):
        self.controls_row.set_visible(
            bool(self.app.config.get("media_show_controls", True))
        )
        self.album_label.set_visible(
            bool(self.app.config.get("media_show_album", True))
            and bool(self._current_album)
        )
        self.progress_section.set_visible(
            bool(self.app.config.get("media_show_progress", True))
        )

    def request_refresh(self):
        if self._fetching or self._destroyed:
            return
        self._fetching = True
        threading.Thread(
            target=self._fetch_worker,
            name="media-refresh",
            daemon=True,
        ).start()

    @staticmethod
    def _run_playerctl(arguments):
        try:
            result = subprocess.run(
                ["playerctl", *arguments],
                capture_output=True,
                text=True,
                timeout=2,
            )
            return result.returncode, result.stdout
        except Exception:
            return 1, ""

    def _fetch_worker(self):
        state = {
            "player": "",
            "status": "No active player",
            "title": "",
            "artist": "",
            "album": "",
            "position": 0.0,
            "length": 0.0,
        }
        try:
            code, output = self._run_playerctl(["-l"])
            players = [
                line.strip()
                for line in output.splitlines()
                if line.strip()
            ]
            chosen = ""
            chosen_status = ""
            for player in players:
                status_code, status_text = self._run_playerctl(
                    ["-p", player, "status"]
                )
                status = (
                    status_text.strip()
                    if status_code == 0
                    else "Stopped"
                )
                if not chosen:
                    chosen = player
                    chosen_status = status
                if status.lower() == "playing":
                    chosen = player
                    chosen_status = status
                    break
            if chosen:
                state["player"] = chosen
                state["status"] = chosen_status or "Stopped"
                metadata_code, metadata_text = self._run_playerctl(
                    [
                        "-p",
                        chosen,
                        "metadata",
                        "--format",
                        "{{title}}\x1f{{artist}}\x1f{{album}}"
                        "\x1f{{position}}\x1f{{mpris:length}}",
                    ]
                )
                if metadata_code == 0:
                    fields = metadata_text.rstrip("\r\n").split("\x1f")
                    while len(fields) < 5:
                        fields.append("")
                    title, artist, album, position, length = fields[:5]
                    try:
                        position_value = float(position or 0.0) / 1e6
                    except (TypeError, ValueError):
                        position_value = 0.0
                    try:
                        length_value = float(length or 0.0) / 1e6
                    except (TypeError, ValueError):
                        length_value = 0.0
                    state.update(
                        {
                            "title": title.strip(),
                            "artist": artist.strip(),
                            "album": album.strip(),
                            "position": max(0.0, position_value),
                            "length": max(0.0, length_value),
                        }
                    )
            elif code != 0:
                state["status"] = "No active player"
        except Exception:
            LOGGER.exception("Media polling failed")
        if not self._destroyed:
            GLib.idle_add(self._finish_refresh, state)

    def _finish_refresh(self, state):
        self._fetching = False
        if self._destroyed:
            return False
        self._render_state(state)
        return False

    @staticmethod
    def _fmt_time(seconds):
        try:
            total = max(0, int(float(seconds)))
        except (TypeError, ValueError):
            total = 0
        hours, remainder = divmod(total, 3600)
        minutes, secs = divmod(remainder, 60)
        if hours:
            return f"{hours}:{minutes:02d}:{secs:02d}"
        return f"{minutes}:{secs:02d}"

    @staticmethod
    def _pretty_player(player):
        name = str(player or "").split(".", 1)[0]
        name = name.replace("_", " ").replace("-", " ").strip()
        return name.capitalize() if name else ""

    def _render_state(self, state):
        if not isinstance(state, dict):
            state = {}
        player = str(state.get("player") or "")
        status = str(state.get("status") or "No active player")
        title = str(state.get("title") or "").strip()
        artist = str(state.get("artist") or "").strip()
        album = str(state.get("album") or "").strip()
        try:
            position = float(state.get("position") or 0.0)
            length = float(state.get("length") or 0.0)
        except (TypeError, ValueError):
            position = 0.0
            length = 0.0
        self.player = player
        self._current_album = album
        if player:
            self.title_label.set_text(title or "Nothing playing")
            self.artist_label.set_text(artist or "Unknown artist")
            self.album_label.set_text(album)
            self.album_label.set_visible(
                bool(self.app.config.get("media_show_album", True))
                and bool(album)
            )
            self.status_label.set_text(status.upper())
            self.play_button.set_label(
                "PAUSE" if status.lower() == "playing" else "PLAY"
            )
            self._set_controls_sensitive(True)
            if length > 0.0:
                fraction = min(1.0, max(0.0, position / length))
                self.progress_bar.set_fraction(fraction)
                self.progress_label.set_text(
                    f"{self._fmt_time(position)} / "
                    f"{self._fmt_time(length)}"
                )
            else:
                self.progress_bar.set_fraction(0.0)
                self.progress_label.set_text("")
            player_name = self._pretty_player(player)
            self.footer.set_text(
                f"{player_name} · {status.capitalize()}"
                if player_name
                else status.capitalize()
            )
        else:
            self.title_label.set_text("No active media")
            self.artist_label.set_text("")
            self.album_label.set_text("")
            self.album_label.set_visible(False)
            self.status_label.set_text(status)
            self.play_button.set_label("PLAY")
            self._set_controls_sensitive(False)
            self.progress_bar.set_fraction(0.0)
            self.progress_label.set_text("")
            self.footer.set_text("No active media session")

    def _on_control_clicked(self, _button, action):
        player = self.player
        if not player:
            self.request_refresh()
            return

        def worker():
            self._run_playerctl(["-p", player, action])
            if not self._destroyed:
                GLib.idle_add(self.request_refresh)

        threading.Thread(
            target=worker, name="media-control", daemon=True
        ).start()

    def destroy(self):
        self._destroyed = True
        if self._timer_id is not None:
            try:
                GLib.source_remove(self._timer_id)
            except Exception:
                pass
            self._timer_id = None
        self.window.destroy()


class PomodoroCard(CardCustomizationMixin):
    PHASE_LABELS = {
        "focus": "FOCUS",
        "short_break": "SHORT BREAK",
        "long_break": "LONG BREAK",
    }

    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
        self.phase = "focus"
        self.running = False
        self.phase_duration = self._phase_duration("focus")
        self.remaining = self.phase_duration
        self.phase_end = None
        self.completed_sessions = 0
        self.focus_streak = 0
        self._destroyed = False
        self._timer_id = None
        self.window = create_layer_window(
            monitor, "omarchy-pomodoro-widget", 470, {}, {}
        )
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        main_box.get_style_context().add_class("card")

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.header = header
        title = make_label("POMODORO", "title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        header.pack_end(
            make_update_button(
                lambda: self.app.refresh_widget("pomodoro"),
                "Reset Pomodoro cycle",
            ),
            False,
            False,
            0,
        )
        header.pack_end(
            make_gear_button(
                self._on_card_settings_clicked,
                "Pomodoro settings",
            ),
            False,
            False,
            0,
        )
        main_box.pack_start(header, False, False, 0)

        self.time_label = make_label("25:00", "pomodoro-time")
        self.time_label.set_xalign(0.5)
        main_box.pack_start(self.time_label, True, True, 0)
        self.phase_label = make_label("FOCUS", "pomodoro-phase")
        self.phase_label.set_xalign(0.5)
        main_box.pack_start(self.phase_label, True, True, 0)

        self.progress = Gtk.ProgressBar()
        self.progress.set_show_text(False)
        self.progress.set_fraction(0.0)
        self.progress.get_style_context().add_class(
            "pomodoro-progress"
        )
        main_box.pack_start(self.progress, False, False, 0)

        controls = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=6
        )
        self.toggle_button = self._make_control_button(
            "START", self._on_toggle_clicked, "Start or pause timer"
        )
        self.skip_button = self._make_control_button(
            "SKIP", self._on_skip_clicked, "Skip to next phase"
        )
        self.reset_button = self._make_control_button(
            "RESET", self._on_reset_clicked, "Reset Pomodoro cycle"
        )
        controls.pack_start(self.toggle_button, False, False, 0)
        controls.pack_start(self.skip_button, False, False, 0)
        controls.pack_start(self.reset_button, False, False, 0)
        main_box.pack_start(controls, False, False, 0)

        self.footer = make_label("", "footer")
        main_box.pack_start(self.footer, False, False, 0)

        self.setup_card_shell("pomodoro", main_box, 470)
        self._update_labels()
        self._timer_id = GLib.timeout_add(100, self._on_tick)

    def _make_control_button(self, label, callback, tooltip):
        button = Gtk.Button(label=label)
        button.set_relief(Gtk.ReliefStyle.NONE)
        button.set_can_focus(False)
        button.set_focus_on_click(False)
        button.set_tooltip_text(tooltip)
        button.get_style_context().add_class("range-btn")
        button.connect("clicked", callback)
        return button

    def _configured_minutes(self, phase):
        defaults = {
            "focus": 25,
            "short_break": 5,
            "long_break": 15,
        }
        key = {
            "focus": "pomodoro_focus_minutes",
            "short_break": "pomodoro_break_minutes",
            "long_break": "pomodoro_long_break_minutes",
        }[phase]
        try:
            value = int(
                round(float(self.app.config.get(key, defaults[phase])))
            )
        except (TypeError, ValueError):
            value = int(defaults[phase])
        return max(1, value)

    def _phase_duration(self, phase):
        return float(self._configured_minutes(phase) * 60)

    def _sessions_before_long_break(self):
        try:
            value = int(
                round(
                    float(
                        self.app.config.get(
                            "pomodoro_sessions_before_long_break", 4
                        )
                    )
                )
            )
        except (TypeError, ValueError):
            value = 4
        return max(2, value)

    def apply_widget_options(self, _width, _scale):
        self.progress.set_visible(
            bool(self.app.config.get("pomodoro_show_progress", True))
        )
        configured = self._phase_duration(self.phase)
        if (
            not self.running
            and abs(configured - self.phase_duration) > 0.01
        ):
            self.phase_duration = configured
            self.remaining = configured
            self.phase_end = None
        self._update_labels()

    def _update_labels(self):
        seconds = max(0, int(math.ceil(self.remaining - 1e-9)))
        minutes, secs = divmod(seconds, 60)
        self.time_label.set_text(f"{minutes:02d}:{secs:02d}")
        self.phase_label.set_text(self.PHASE_LABELS.get(self.phase, "FOCUS"))
        if self.phase_duration > 0.0:
            fraction = 1.0 - self.remaining / self.phase_duration
        else:
            fraction = 0.0
        self.progress.set_fraction(min(1.0, max(0.0, fraction)))
        self.toggle_button.set_label("PAUSE" if self.running else "START")
        self.footer.set_text(
            f"Completed {self.completed_sessions} sessions · "
            f"Cycle {self.focus_streak}/"
            f"{self._sessions_before_long_break()}"
        )

    def _on_tick(self):
        if self._destroyed:
            return False
        if self.running:
            now = time.monotonic()
            if self.phase_end is None:
                self.phase_end = now + self.remaining
            self.remaining = max(0.0, self.phase_end - now)
            if self.remaining <= 0.0:
                self._complete_phase()
            else:
                self._update_labels()
        return True

    def _next_phase(self, completed_focus):
        if self.phase == "focus":
            if completed_focus:
                self.completed_sessions += 1
                self.focus_streak += 1
            if self.focus_streak >= self._sessions_before_long_break():
                return "long_break"
            return "short_break"
        if self.phase == "long_break":
            self.focus_streak = 0
        return "focus"

    def _switch_phase(self, next_phase, run):
        self.phase = next_phase
        self.phase_duration = self._phase_duration(next_phase)
        self.remaining = self.phase_duration
        self.phase_end = (
            time.monotonic() + self.remaining if run else None
        )
        self.running = bool(run)
        self._update_labels()

    def _complete_phase(self):
        was_running = self.running
        auto_start = bool(
            self.app.config.get("pomodoro_auto_start", True)
        )
        next_phase = self._next_phase(completed_focus=True)
        self._switch_phase(next_phase, was_running and auto_start)

    def _on_toggle_clicked(self, _button):
        if self.running:
            if self.phase_end is not None:
                self.remaining = max(
                    0.0, self.phase_end - time.monotonic()
                )
            self.running = False
            self.phase_end = None
        else:
            if self.remaining <= 0.01:
                self.remaining = self.phase_duration
            self.running = True
            self.phase_end = time.monotonic() + self.remaining
        self._update_labels()

    def _on_skip_clicked(self, _button):
        was_running = self.running
        auto_start = bool(
            self.app.config.get("pomodoro_auto_start", True)
        )
        next_phase = self._next_phase(completed_focus=False)
        self._switch_phase(next_phase, was_running and auto_start)

    def _on_reset_clicked(self, _button):
        self.reset_timer()

    def reset_timer(self):
        self.phase = "focus"
        self.running = False
        self.focus_streak = 0
        self.completed_sessions = 0
        self.phase_duration = self._phase_duration("focus")
        self.remaining = self.phase_duration
        self.phase_end = None
        self._update_labels()

    def destroy(self):
        self._destroyed = True
        if self._timer_id is not None:
            try:
                GLib.source_remove(self._timer_id)
            except Exception:
                pass
            self._timer_id = None
        self.window.destroy()


class MixerCard(CardCustomizationMixin):
    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
        self.data = {}
        self._fetching = False
        self._destroyed = False
        self._timer_id = None
        self.window = create_layer_window(
            monitor, "omarchy-mixer-widget", 470, {}, {}
        )
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        main_box.get_style_context().add_class("card")

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.header = header
        title = make_label("SYSTEM MIXER", "title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        header.pack_end(
            make_update_button(
                lambda: self.app.refresh_widget("mixer"),
                "Update mixer levels",
            ),
            False,
            False,
            0,
        )
        header.pack_end(
            make_gear_button(
                self._on_card_settings_clicked,
                "Mixer settings",
            ),
            False,
            False,
            0,
        )
        main_box.pack_start(header, False, False, 0)

        self.rows = {}
        for key, label in (
            ("volume", "VOLUME"),
            ("microphone", "MICROPHONE"),
            ("brightness", "BRIGHTNESS"),
        ):
            row_box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL, spacing=2
            )
            heading = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=6
            )
            name_label = make_label(label, "mixer-label")
            name_label.set_hexpand(True)
            right = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=4
            )
            value_label = make_label("--", "mixer-value")
            right.pack_start(value_label, False, False, 0)
            buttons = {}
            if key in ("volume", "microphone"):
                mute_button = self._make_button(
                    "MUTE",
                    self._on_mute_clicked,
                    key,
                    tooltip="Mute or unmute " + key,
                )
                right.pack_start(mute_button, False, False, 0)
                buttons["mute"] = mute_button
            minus_button = self._make_button(
                "-",
                self._on_step_clicked,
                key,
                -5,
                tooltip=f"Lower {key}",
            )
            plus_button = self._make_button(
                "+",
                self._on_step_clicked,
                key,
                5,
                tooltip=f"Raise {key}",
            )
            right.pack_start(minus_button, False, False, 0)
            right.pack_start(plus_button, False, False, 0)
            buttons["minus"] = minus_button
            buttons["plus"] = plus_button
            heading.pack_start(name_label, True, True, 0)
            heading.pack_end(right, False, False, 0)
            row_box.pack_start(heading, False, False, 0)
            progress = Gtk.ProgressBar()
            progress.set_show_text(False)
            progress.set_fraction(0.0)
            progress.set_size_request(422, -1)
            progress.get_style_context().add_class("mixer-progress")
            row_box.pack_start(progress, False, False, 0)
            main_box.pack_start(row_box, False, False, 0)
            self.rows[key] = {
                "box": row_box,
                "value": value_label,
                "progress": progress,
                "buttons": buttons,
            }

        self.footer = make_label(
            "Waiting for audio and display devices", "footer"
        )
        main_box.pack_start(self.footer, False, False, 0)

        self.setup_card_shell("mixer", main_box, 470)
        self.request_refresh()
        self._timer_id = GLib.timeout_add(1500, self._on_timer)

    @staticmethod
    def _make_button(label, callback, key, *args, tooltip=None):
        button = Gtk.Button(label=label)
        button.set_relief(Gtk.ReliefStyle.NONE)
        button.set_can_focus(False)
        button.set_focus_on_click(False)
        if tooltip:
            button.set_tooltip_text(tooltip)
        button.get_style_context().add_class("range-btn")
        button.connect("clicked", callback, key, *args)
        return button

    def _is_active(self):
        return _widget_card_active(self, "mixer")

    def _on_timer(self):
        if self._destroyed:
            return False
        if self._is_active():
            self.request_refresh()
        return True

    def apply_widget_options(self, width, scale):
        self.rows["microphone"]["box"].set_visible(
            bool(self.app.config.get("mixer_show_microphone", True))
        )
        self.rows["brightness"]["box"].set_visible(
            bool(self.app.config.get("mixer_show_brightness", True))
        )
        progress_width = max(160, int(round(width - 48.0 * scale)))
        for row in self.rows.values():
            row["progress"].set_size_request(progress_width, -1)

    def request_refresh(self):
        if self._fetching or self._destroyed:
            return
        self._fetching = True
        threading.Thread(
            target=self._fetch_worker,
            name="mixer-refresh",
            daemon=True,
        ).start()

    @staticmethod
    def _read_wpctl(target):
        try:
            result = subprocess.run(
                ["wpctl", "get-volume", target],
                capture_output=True,
                text=True,
                timeout=2,
            )
            if result.returncode != 0:
                return {"ok": False}
            match = re.search(
                r"Volume:\s*([0-9.]+)(\s*\[MUTED\])?",
                result.stdout,
            )
            if not match:
                return {"ok": False}
            return {
                "ok": True,
                "value": max(0.0, float(match.group(1))),
                "muted": bool(match.group(2)),
            }
        except Exception:
            return {"ok": False}

    @staticmethod
    def _read_brightness():
        try:
            result = subprocess.run(
                ["brightnessctl", "-m"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            if result.returncode != 0:
                return {"ok": False}
            lines = [
                line.strip()
                for line in result.stdout.splitlines()
                if line.strip()
            ]
            if not lines:
                return {"ok": False}
            fields = [
                field.strip().rstrip("%")
                for field in lines[0].split(",")
            ]
            if len(fields) < 4:
                return {"ok": False}
            current = float(fields[2])
            maximum = float(fields[-1])
            if maximum <= 0.0:
                return {"ok": False}
            return {
                "ok": True,
                "value": max(0.0, current / maximum),
                "muted": False,
            }
        except Exception:
            return {"ok": False}

    def _fetch_worker(self):
        data = {
            "volume": self._read_wpctl("@DEFAULT_AUDIO_SINK@"),
            "microphone": self._read_wpctl(
                "@DEFAULT_AUDIO_SOURCE@"
            ),
            "brightness": self._read_brightness(),
        }
        if not self._destroyed:
            GLib.idle_add(self._finish_refresh, data)

    def _finish_refresh(self, data):
        self._fetching = False
        if self._destroyed:
            return False
        self.update(data)
        return False

    def update(self, data):
        if not isinstance(data, dict):
            data = {}
        self.data = data
        for key, row in self.rows.items():
            item = data.get(key)
            if isinstance(item, dict) and item.get("ok"):
                try:
                    value = max(0.0, float(item.get("value", 0.0)))
                except (TypeError, ValueError):
                    value = 0.0
                muted = bool(item.get("muted"))
                text = f"{int(round(value * 100))}%"
                if muted:
                    text += " · MUTED"
                row["value"].set_text(text)
                row["progress"].set_fraction(
                    min(1.0, max(0.0, value))
                )
            else:
                row["value"].set_text("--")
                row["progress"].set_fraction(0.0)
        if any(
            isinstance(data.get(key), dict)
            and data[key].get("ok")
            for key in self.rows
        ):
            self.footer.set_text(
                "Updated " + time.strftime("%H:%M:%S")
            )
        else:
            self.footer.set_text(
                "Waiting for audio and display devices"
            )

    def _run_command(self, arguments):
        def worker():
            try:
                subprocess.run(
                    arguments,
                    capture_output=True,
                    timeout=2,
                )
            except Exception:
                LOGGER.exception("Mixer command failed")
            if not self._destroyed:
                GLib.idle_add(self.request_refresh)

        threading.Thread(
            target=worker, name="mixer-command", daemon=True
        ).start()

    def _target_for(self, key):
        if key == "volume":
            return (
                "wpctl",
                "@DEFAULT_AUDIO_SINK@",
            )
        if key == "microphone":
            return (
                "wpctl",
                "@DEFAULT_AUDIO_SOURCE@",
            )
        return ("brightnessctl", "")

    def _on_step_clicked(self, _button, key, delta):
        try:
            step = int(delta)
        except (TypeError, ValueError):
            return
        suffix = f"{abs(step)}%{'+' if step > 0 else '-'}"
        if key == "brightness":
            self._run_command(
                ["brightnessctl", "set", suffix]
            )
            return
        program, target = self._target_for(key)
        self._run_command(
            [program, "set-volume", target, suffix]
        )

    def _on_mute_clicked(self, _button, key):
        if key not in ("volume", "microphone"):
            return
        program, target = self._target_for(key)
        self._run_command(
            [program, "set-mute", target, "toggle"]
        )

    def destroy(self):
        self._destroyed = True
        if self._timer_id is not None:
            try:
                GLib.source_remove(self._timer_id)
            except Exception:
                pass
            self._timer_id = None
        self.window.destroy()


class TouchCard(CardCustomizationMixin):
    TOUCH_OPTION = "input:touchdevice:enabled"

    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
        self.enabled = bool(app.config.get("touch_enabled", True))
        self.available = True
        self.device_name = ""
        self._timer_id = None
        self._destroyed = False
        self.window = create_layer_window(
            monitor, "omarchy-touch-widget", 470, {}, {}
        )
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        main_box.get_style_context().add_class("card")

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.header = header
        title = make_label("TOUCHSCREEN", "title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        header.pack_end(
            make_update_button(
                lambda: self.app.refresh_widget("touch"),
                "Refresh touchscreen state",
            ),
            False,
            False,
            0,
        )
        header.pack_end(
            make_gear_button(
                self._on_card_settings_clicked,
                "Touchscreen settings",
            ),
            False,
            False,
            0,
        )
        main_box.pack_start(header, False, False, 0)

        self.state_label = make_label("ON", "touch-state")
        main_box.pack_start(self.state_label, False, False, 0)
        self.device_label = make_label(
            "Touchscreen input", "touch-device"
        )
        self.device_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.device_label.set_max_width_chars(54)
        main_box.pack_start(self.device_label, False, False, 0)

        self.toggle_button = Gtk.Button(label="Turn Off")
        self.toggle_button.set_relief(Gtk.ReliefStyle.NONE)
        self.toggle_button.set_can_focus(False)
        self.toggle_button.set_focus_on_click(False)
        self.toggle_button.get_style_context().add_class(
            "touch-toggle"
        )
        self.toggle_button.connect(
            "clicked", self._on_toggle_clicked
        )
        main_box.pack_start(self.toggle_button, False, False, 0)

        self.hint_label = make_label(
            "Turns touchscreen input on or off in Hyprland", "footer"
        )
        main_box.pack_start(self.hint_label, False, False, 0)
        self.footer = make_label(
            "Hyprland input:touchdevice:enabled", "footer"
        )
        main_box.pack_start(self.footer, False, False, 0)

        self.setup_card_shell("touch", main_box, 470)
        if not getattr(self.app, "_touch_state_restored", False):
            self.app._touch_state_restored = True
            desired = bool(self.app.config.get("touch_enabled", True))
            self._apply_touch_state(desired, persist=False)
        self.refresh()
        self._timer_id = GLib.timeout_add(2500, self._on_timer)

    def _read_touch_enabled(self):
        text = hyprland_request(
            "j/getoption " + self.TOUCH_OPTION
        )
        if not text:
            return None
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            return None
        value = data.get("bool")
        if isinstance(value, bool):
            return value
        return None

    def _refresh_device_names(self):
        text = hyprland_request("j/devices")
        if not text:
            return
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            return
        names = []
        for item in data.get("touch") or []:
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip()
                if name:
                    names.append(name)
        self.device_name = " · ".join(names)

    def _apply_touch_state(self, enabled, persist=True):
        desired = "true" if enabled else "false"
        response = hyprland_request(
            "keyword " + self.TOUCH_OPTION + " " + desired
        )
        if not response or "unknown request" in response:
            response = hyprland_request(
                "eval hl.config({ input = { touchdevice = { enabled = "
                + desired
                + " } } })"
            )
        actual = self._read_touch_enabled()
        if response is None or actual is None:
            self.available = False
            self._render()
            return False
        self.available = True
        self.enabled = bool(actual)
        if bool(self.app.config.get("touch_enabled", True)) != self.enabled:
            self.app.config["touch_enabled"] = self.enabled
            if persist:
                self.app._schedule_save_config()
        self._render()
        return True

    def refresh(self):
        actual = self._read_touch_enabled()
        if actual is None:
            self.available = False
        else:
            self.available = True
            if actual != self.enabled:
                self.enabled = bool(actual)
                if bool(self.app.config.get("touch_enabled", True)) != self.enabled:
                    self.app.config["touch_enabled"] = self.enabled
                    self.app._schedule_save_config()
        if not self.device_name:
            self._refresh_device_names()
        self._render()

    def _render(self):
        if not self.available:
            self.state_label.set_text("UNAVAILABLE")
            self.state_label.get_style_context().add_class("off")
            self.toggle_button.set_label("Unavailable")
            self.toggle_button.set_sensitive(False)
            self.toggle_button.get_style_context().add_class("off")
            self.device_label.set_text("Touchscreen input")
            return
        enabled = bool(self.enabled)
        self.state_label.set_text("ON" if enabled else "OFF")
        context = self.state_label.get_style_context()
        if enabled:
            context.remove_class("off")
        else:
            context.add_class("off")
        self.toggle_button.set_label(
            "Turn Off" if enabled else "Turn On"
        )
        self.toggle_button.set_sensitive(True)
        button_context = self.toggle_button.get_style_context()
        if enabled:
            button_context.remove_class("off")
        else:
            button_context.add_class("off")
        self.device_label.set_text(
            self.device_name or "Touchscreen input"
        )

    def apply_widget_options(self, _width, _scale):
        self.state_label.set_visible(
            bool(self.app.config.get("touch_show_status", True))
        )
        self.device_label.set_visible(
            bool(self.app.config.get("touch_show_device", True))
        )
        self.hint_label.set_visible(
            bool(self.app.config.get("touch_show_hint", True))
        )

    def _on_toggle_clicked(self, _button):
        self._apply_touch_state(not self.enabled, persist=True)

    def _on_timer(self):
        if self._destroyed:
            return False
        if _widget_card_active(self, "touch"):
            self.refresh()
        return True

    def destroy(self):
        self._destroyed = True
        if self._timer_id is not None:
            try:
                GLib.source_remove(self._timer_id)
            except Exception:
                pass
            self._timer_id = None
        self.window.destroy()


class SensorsCard(CardCustomizationMixin):
    ROWS = (
        ("GPU", "gpu"),
        ("STORAGE", "storage"),
        ("WIFI", "wifi"),
        ("FANS", "fans"),
    )

    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
        self.data = {}
        self._fetching = False
        self._destroyed = False
        self._timer_id = None
        self.window = create_layer_window(
            monitor, "omarchy-sensors-widget", 600, {}, {}
        )
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        main_box.get_style_context().add_class("card")

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.header = header
        title = make_label("THERMAL SENSORS", "title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        header.pack_end(
            make_update_button(
                lambda: self.app.refresh_widget("sensors"),
                "Refresh sensor readings",
            ),
            False,
            False,
            0,
        )
        header.pack_end(
            make_gear_button(
                self._on_card_settings_clicked,
                "Sensors settings",
            ),
            False,
            False,
            0,
        )
        main_box.pack_start(header, False, False, 0)

        summary = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=14
        )
        self.primary_label = make_label("--", "battery-percent")
        summary.pack_start(self.primary_label, False, False, 0)
        status_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=1
        )
        self.primary_status = make_label(
            "Reading sensors...", "battery-status"
        )
        self.primary_detail = make_label("", "footer")
        status_box.pack_start(self.primary_status, False, False, 0)
        status_box.pack_start(self.primary_detail, False, False, 0)
        summary.pack_start(status_box, True, True, 0)
        main_box.pack_start(summary, False, False, 0)

        grid = Gtk.Grid(column_spacing=14, row_spacing=4)
        self.key_labels = {}
        self.values = {}
        self.details = {}
        for row_index, (label_text, key) in enumerate(self.ROWS):
            key_label = make_label(label_text, "key")
            value_label = make_label("--", "value")
            detail_label = make_label("", "metric-detail")
            self.key_labels[key] = key_label
            self.values[key] = value_label
            self.details[key] = detail_label
            grid.attach(key_label, 0, row_index, 1, 1)
            grid.attach(value_label, 1, row_index, 1, 1)
            grid.attach(detail_label, 2, row_index, 1, 1)
        main_box.pack_start(grid, False, False, 0)

        self.footer = make_label("Reading sensors...", "footer")
        main_box.pack_start(self.footer, False, False, 0)
        self.setup_card_shell("sensors", main_box, 600)
        self.request_refresh()
        self._timer_id = GLib.timeout_add(2000, self._on_timer)

    def apply_widget_options(self, _width, _scale):
        visibility = {
            "gpu": bool(self.app.config.get("sensors_show_gpu", True)),
            "storage": bool(
                self.app.config.get("sensors_show_storage", True)
            ),
            "wifi": bool(self.app.config.get("sensors_show_wifi", True)),
            "fans": bool(self.app.config.get("sensors_show_fans", True)),
        }
        show_details = bool(
            self.app.config.get("sensors_show_details", True)
        )
        for _label, key in self.ROWS:
            visible = visibility.get(key, True)
            self.key_labels[key].set_visible(visible)
            self.values[key].set_visible(visible)
            self.details[key].set_visible(visible and show_details)

    def _on_timer(self):
        if self._destroyed:
            return False
        if _widget_card_active(self, "sensors"):
            self.request_refresh()
        return True

    def request_refresh(self):
        if self._fetching or self._destroyed:
            return
        self._fetching = True
        threading.Thread(
            target=self._fetch_worker,
            name="sensors-refresh",
            daemon=True,
        ).start()

    @staticmethod
    def _parse_sensors(output):
        payload = json.loads(output)
        if not isinstance(payload, dict):
            return {"ok": False}
        package_values = []
        core_values = []
        gpu_values = []
        storage_values = []
        wifi_values = []
        fans = {}
        for chip, features in payload.items():
            if not isinstance(features, dict):
                continue
            chip_lower = str(chip).lower()
            for label, readings in features.items():
                if not isinstance(readings, dict):
                    continue
                label_lower = str(label).lower()
                for key, value in readings.items():
                    if not isinstance(value, (int, float)):
                        continue
                    if key.startswith("fan") and key.endswith("_input"):
                        fan_label = str(label)
                        fans[fan_label] = max(
                            fans.get(fan_label, 0.0), float(value)
                        )
                    elif key.startswith("temp") and key.endswith("_input"):
                        temp = float(value)
                        if (
                            "coretemp" in chip_lower
                            or "k10temp" in chip_lower
                            or "zenpower" in chip_lower
                        ):
                            if (
                                "package" in label_lower
                                or "tctl" in label_lower
                                or "tccd" in label_lower
                            ):
                                package_values.append(temp)
                            elif (
                                "core" in label_lower
                                or "tccd" in label_lower
                            ):
                                core_values.append(temp)
                        elif "thinkpad" in chip_lower:
                            if label_lower == "cpu":
                                package_values.append(temp)
                        elif "nvme" in chip_lower:
                            if "composite" in label_lower or label_lower.startswith("temp1"):
                                storage_values.append(temp)
                        elif (
                            "gpu" in chip_lower
                            or "amdgpu" in chip_lower
                            or "nouveau" in chip_lower
                            or "nvidia" in chip_lower
                        ):
                            gpu_values.append(temp)
                        elif "iwlwifi" in chip_lower or "wifi" in chip_lower:
                            wifi_values.append(temp)
        cpu_package = max(package_values) if package_values else None
        cpu_peak = max(core_values) if core_values else cpu_package
        cpu_value = cpu_package
        if cpu_value is None and core_values:
            cpu_value = max(core_values)
        fans_list = [
            (label, speed)
            for label, speed in sorted(fans.items())
        ]
        ok = any(
            value is not None
            for value in (
                cpu_value,
                max(gpu_values) if gpu_values else None,
                max(storage_values) if storage_values else None,
                max(wifi_values) if wifi_values else None,
            )
        ) or bool(fans_list)
        return {
            "ok": ok,
            "cpu": cpu_value,
            "cpu_peak": cpu_peak,
            "cpu_cores": len(core_values),
            "gpu": max(gpu_values) if gpu_values else None,
            "storage": max(storage_values) if storage_values else None,
            "wifi": max(wifi_values) if wifi_values else None,
            "fans": fans_list,
        }

    def _fetch_worker(self):
        data = {"ok": False}
        try:
            result = subprocess.run(
                ["sensors", "-j"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.returncode == 0 and result.stdout.strip():
                data = self._parse_sensors(result.stdout)
            else:
                data["error"] = (
                    " ".join((result.stderr or "").split())
                    or "sensors returned no data"
                )
        except Exception as exc:
            data["error"] = str(exc)
        data["updated"] = time.time()
        if not self._destroyed:
            GLib.idle_add(self._finish_refresh, data)

    def _finish_refresh(self, data):
        self._fetching = False
        if self._destroyed:
            return False
        self.update(data)
        return False

    @staticmethod
    def _fmt_temp(value):
        if isinstance(value, (int, float)):
            return f"{float(value):.0f}°C"
        return "N/A"

    def update(self, data):
        self.data = data if isinstance(data, dict) else {}
        data = self.data
        if not data.get("ok"):
            self.primary_label.set_text("--")
            self.primary_status.set_text("Sensors unavailable")
            self.primary_detail.set_text("")
            for key in self.values:
                self.values[key].set_text("--")
                self.details[key].set_text("")
            error = " ".join(str(data.get("error") or "").split())
            self.footer.set_text(error[:80] or "Could not read sensors")
            return
        self.primary_label.set_text(self._fmt_temp(data.get("cpu")))
        peak = data.get("cpu_peak")
        cores = int(data.get("cpu_cores") or 0)
        if cores:
            detail = f"peak {self._fmt_temp(peak)}"
            if cores > 1:
                detail += f" · {cores} cores"
            self.primary_status.set_text("CPU package")
            self.primary_detail.set_text(detail)
        else:
            self.primary_status.set_text("CPU")
            self.primary_detail.set_text("")
        gpu = data.get("gpu")
        self.values["gpu"].set_text(self._fmt_temp(gpu))
        self.details["gpu"].set_text(
            "GPU package" if gpu is not None else "No GPU sensor"
        )
        storage = data.get("storage")
        self.values["storage"].set_text(self._fmt_temp(storage))
        self.details["storage"].set_text(
            "NVMe" if storage is not None else "No NVMe sensor"
        )
        wifi = data.get("wifi")
        self.values["wifi"].set_text(self._fmt_temp(wifi))
        self.details["wifi"].set_text(
            "Wireless" if wifi is not None else "No Wi-Fi sensor"
        )
        fans = data.get("fans") or []
        if fans:
            speeds = " / ".join(
                f"{int(round(speed))}" for _label, speed in fans
            )
            self.values["fans"].set_text(speeds + " RPM")
            self.details["fans"].set_text(
                " / ".join(str(label) for label, _speed in fans)
            )
        else:
            self.values["fans"].set_text("N/A")
            self.details["fans"].set_text("No fan sensor")
        updated = float(data.get("updated") or 0.0)
        self.footer.set_text(
            "Updated " + time.strftime("%H:%M:%S", time.localtime(updated))
            if updated
            else "Sensor readings"
        )

    def destroy(self):
        self._destroyed = True
        if self._timer_id is not None:
            try:
                GLib.source_remove(self._timer_id)
            except Exception:
                pass
            self._timer_id = None
        self.window.destroy()


class StopwatchCard(CardCustomizationMixin):
    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
        self.elapsed = 0.0
        self.started_at = None
        self.running = False
        self.laps = []
        self._timer_id = None
        self._destroyed = False
        self.window = create_layer_window(
            monitor, "omarchy-stopwatch-widget", 470, {}, {}
        )
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        main_box.get_style_context().add_class("card")

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.header = header
        title = make_label("STOPWATCH", "title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        header.pack_end(
            make_update_button(
                lambda: self.app.refresh_widget("stopwatch"),
                "Reset stopwatch",
            ),
            False,
            False,
            0,
        )
        header.pack_end(
            make_gear_button(
                self._on_card_settings_clicked,
                "Stopwatch settings",
            ),
            False,
            False,
            0,
        )
        main_box.pack_start(header, False, False, 0)

        self.time_label = make_label("00:00", "stopwatch-time")
        self.time_label.set_xalign(0.5)
        main_box.pack_start(self.time_label, True, True, 0)
        self.status_label = make_label("READY", "stopwatch-status")
        self.status_label.set_xalign(0.5)
        main_box.pack_start(self.status_label, True, True, 0)

        controls = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=6
        )
        self.toggle_button = self._make_button(
            "START", self._on_toggle_clicked, "Start or stop"
        )
        self.lap_button = self._make_button(
            "LAP", self._on_lap_clicked, "Record a lap"
        )
        self.reset_button = self._make_button(
            "RESET", self._on_reset_clicked, "Reset stopwatch"
        )
        controls.pack_start(self.toggle_button, False, False, 0)
        controls.pack_start(self.lap_button, False, False, 0)
        controls.pack_start(self.reset_button, False, False, 0)
        main_box.pack_start(controls, False, False, 0)

        self.laps_label = make_label("No laps yet", "stopwatch-laps")
        main_box.pack_start(self.laps_label, False, False, 0)
        self.footer = make_label("0 laps recorded", "footer")
        main_box.pack_start(self.footer, False, False, 0)

        self.setup_card_shell("stopwatch", main_box, 470)
        self._update_labels()
        self._timer_id = GLib.timeout_add(50, self._on_tick)

    def _make_button(self, label, callback, tooltip):
        button = Gtk.Button(label=label)
        button.set_relief(Gtk.ReliefStyle.NONE)
        button.set_can_focus(False)
        button.set_focus_on_click(False)
        button.set_tooltip_text(tooltip)
        button.get_style_context().add_class("range-btn")
        button.connect("clicked", callback)
        return button

    def _elapsed_now(self):
        if self.running and self.started_at is not None:
            return self.elapsed + (
                time.monotonic() - self.started_at
            )
        return self.elapsed

    def _format_time(self, seconds):
        total_centis = max(0, int(seconds * 100.0))
        centis = total_centis % 100
        whole_seconds = total_centis // 100
        hours, remainder = divmod(whole_seconds, 3600)
        minutes, secs = divmod(remainder, 60)
        show_ms = bool(
            self.app.config.get(
                "stopwatch_show_milliseconds", True
            )
        )
        prefix = f"{hours:d}:" if hours else ""
        if show_ms:
            return (
                f"{prefix}{minutes:02d}:{secs:02d}.{centis:02d}"
            )
        return f"{prefix}{minutes:02d}:{secs:02d}"

    def _update_labels(self):
        current = self._elapsed_now()
        self.time_label.set_text(self._format_time(current))
        if self.running:
            status = "RUNNING"
        elif current > 0.0:
            status = "PAUSED"
        else:
            status = "READY"
        self.status_label.set_text(status)
        self.toggle_button.set_label(
            "STOP" if self.running else "START"
        )
        self.lap_button.set_sensitive(current > 0.0)
        show_laps = bool(
            self.app.config.get("stopwatch_show_laps", True)
        )
        self.laps_label.set_visible(show_laps)
        if show_laps:
            try:
                max_laps = int(
                    self.app.config.get("stopwatch_max_laps", 3)
                )
            except (TypeError, ValueError):
                max_laps = 3
            max_laps = max(1, min(8, max_laps))
            if self.laps:
                start = max(0, len(self.laps) - max_laps)
                lines = [
                    f"LAP {index + 1:02d}   "
                    f"{self._format_time(self.laps[index])}"
                    for index in range(start, len(self.laps))
                ]
                self.laps_label.set_text("\n".join(lines))
            else:
                self.laps_label.set_text("No laps yet")
        self.footer.set_text(f"{len(self.laps)} laps recorded")

    def apply_widget_options(self, _width, _scale):
        self.status_label.set_visible(
            bool(self.app.config.get("stopwatch_show_status", True))
        )
        self._update_labels()

    def _on_tick(self):
        if self._destroyed:
            return False
        if self.running:
            self._update_labels()
        return True

    def _on_toggle_clicked(self, _button):
        if self.running:
            self.elapsed = self._elapsed_now()
            self.started_at = None
            self.running = False
        else:
            self.started_at = time.monotonic()
            self.running = True
        self._update_labels()

    def _on_lap_clicked(self, _button):
        current = self._elapsed_now()
        if current > 0.0:
            self.laps.append(current)
            if len(self.laps) > 200:
                self.laps = self.laps[-200:]
            self._update_labels()

    def _on_reset_clicked(self, _button):
        self.reset()

    def reset(self):
        self.elapsed = 0.0
        self.started_at = None
        self.running = False
        self.laps = []
        self._update_labels()

    def destroy(self):
        self._destroyed = True
        if self._timer_id is not None:
            try:
                GLib.source_remove(self._timer_id)
            except Exception:
                pass
            self._timer_id = None
        self.window.destroy()


class UpdatesCard(CardCustomizationMixin):
    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
        self.data = self._load_cache()
        self._fetching = False
        self._destroyed = False
        self._timer_id = None
        self.window = create_layer_window(
            monitor, "omarchy-updates-widget", 600, {}, {}
        )
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        main_box.get_style_context().add_class("card")

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.header = header
        title = make_label("SYSTEM UPDATES", "title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        header.pack_end(
            make_update_button(
                lambda: self.app.refresh_widget("updates"),
                "Check for updates",
            ),
            False,
            False,
            0,
        )
        header.pack_end(
            make_gear_button(
                self._on_card_settings_clicked,
                "Updates settings",
            ),
            False,
            False,
            0,
        )
        main_box.pack_start(header, False, False, 0)

        summary = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=14
        )
        self.count_label = make_label("--", "updates-count")
        summary.pack_start(self.count_label, False, False, 0)
        status_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=1
        )
        self.status_label = make_label(
            "Checking for updates...", "updates-status"
        )
        status_box.pack_start(self.status_label, False, False, 0)
        summary.pack_start(status_box, True, True, 0)
        main_box.pack_start(summary, False, False, 0)

        self.packages_label = make_label("", "updates-list")
        self.packages_label.set_line_wrap(True)
        self.packages_label.set_max_width_chars(72)
        main_box.pack_start(self.packages_label, False, False, 0)
        self.omarchy_label = make_label("", "footer")
        self.omarchy_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.omarchy_label.set_max_width_chars(70)
        main_box.pack_start(self.omarchy_label, False, False, 0)
        self.footer = make_label("Not checked yet", "footer")
        main_box.pack_start(self.footer, False, False, 0)

        self.setup_card_shell("updates", main_box, 600)
        if self.data:
            self.update(self.data)
        self._maybe_request_refresh()
        self._timer_id = GLib.timeout_add_seconds(60, self._on_timer)

    @staticmethod
    def _load_cache():
        try:
            if UPDATES_CACHE_PATH.exists():
                data = json.loads(UPDATES_CACHE_PATH.read_text())
                return data if isinstance(data, dict) else {}
        except Exception:
            LOGGER.exception("Could not read update cache")
        return {}

    @staticmethod
    def _save_cache(data):
        try:
            temporary = UPDATES_CACHE_PATH.with_suffix(".tmp")
            temporary.write_text(
                json.dumps(data, ensure_ascii=False, indent=2)
            )
            os.replace(temporary, UPDATES_CACHE_PATH)
        except Exception:
            LOGGER.exception("Could not save update cache")

    def _maybe_request_refresh(self):
        try:
            interval = max(
                300,
                int(
                    self.app.config.get(
                        "updates_refresh_seconds", 1800
                    )
                ),
            )
        except (TypeError, ValueError):
            interval = 1800
        checked = float(self.data.get("checked_at") or 0.0)
        if not self.data or time.time() - checked >= interval:
            self.request_refresh()

    def apply_widget_options(self, _width, _scale):
        self.packages_label.set_visible(
            bool(self.app.config.get("updates_show_packages", True))
        )
        self.omarchy_label.set_visible(
            bool(self.app.config.get("updates_show_omarchy", True))
        )
        if self.data:
            self.update(self.data)

    def _on_timer(self):
        if self._destroyed:
            return False
        if _widget_card_active(self, "updates"):
            self._maybe_request_refresh()
        return True

    def request_refresh(self):
        if self._fetching or self._destroyed:
            return
        self._fetching = True
        threading.Thread(
            target=self._fetch_worker,
            name="updates-refresh",
            daemon=True,
        ).start()

    def _fetch_worker(self):
        result = {
            "packages": [],
            "count": 0,
            "omarchy": "",
            "error": "",
            "checked_at": time.time(),
        }
        try:
            proc = subprocess.run(
                ["checkupdates"],
                capture_output=True,
                text=True,
                timeout=45,
            )
            packages = []
            for line in (proc.stdout or "").splitlines():
                line = line.strip()
                if not line:
                    continue
                parts = line.split()
                if len(parts) >= 4 and parts[2] == "->":
                    packages.append(
                        {
                            "name": parts[0],
                            "old": parts[1],
                            "new": parts[3],
                        }
                    )
                else:
                    packages.append(
                        {
                            "name": parts[0],
                            "old": "",
                            "new": "",
                        }
                    )
            if proc.returncode not in (0, 2) and not packages:
                message = " ".join((proc.stderr or "").split())
                raise RuntimeError(
                    message or f"checkupdates exited {proc.returncode}"
                )
            result["packages"] = packages
            result["count"] = len(packages)
        except Exception as exc:
            result["error"] = " ".join(str(exc).split())[:200]
        try:
            omarchy_bin = shutil.which(
                "omarchy-update-available"
            ) or str(
                Path.home()
                / ".local/share/omarchy/bin/omarchy-update-available"
            )
            proc = subprocess.run(
                [omarchy_bin],
                capture_output=True,
                text=True,
                timeout=20,
            )
            text = " ".join(
                (proc.stdout or proc.stderr or "").split()
            )
            if text:
                result["omarchy"] = text
        except Exception:
            result["omarchy"] = "Omarchy update check failed"
        if not self._destroyed:
            GLib.idle_add(self._finish_refresh, result)

    def _finish_refresh(self, data):
        self._fetching = False
        if self._destroyed:
            return False
        self._save_cache(data)
        self.update(data)
        return False

    def update(self, data):
        self.data = data if isinstance(data, dict) else {}
        data = self.data
        error = " ".join(str(data.get("error") or "").split())
        packages = data.get("packages") or []
        count = int(data.get("count") or len(packages))
        checked = float(data.get("checked_at") or 0.0)
        if error and not packages:
            self.count_label.set_text("--")
            self.status_label.set_text("Update check failed")
            self.packages_label.set_text(error[:140])
            self.omarchy_label.set_text(
                str(data.get("omarchy") or "")
            )
            self.footer.set_text(
                "Checked "
                + time.strftime("%H:%M", time.localtime(checked))
                if checked
                else error[:80]
            )
            return
        self.count_label.set_text(str(count))
        if count:
            self.status_label.set_text(
                f"{count} package update"
                + ("" if count == 1 else "s")
                + " available"
            )
        else:
            self.status_label.set_text("System is up to date")
        try:
            max_packages = int(
                self.app.config.get("updates_max_packages", 5)
            )
        except (TypeError, ValueError):
            max_packages = 5
        max_packages = max(1, min(12, max_packages))
        show_versions = bool(
            self.app.config.get("updates_show_versions", True)
        )
        if bool(self.app.config.get("updates_show_packages", True)):
            if packages:
                lines = []
                for item in packages[:max_packages]:
                    name = str(item.get("name") or "package")
                    old = str(item.get("old") or "")
                    new = str(item.get("new") or "")
                    if show_versions and old and new:
                        line = f"{name}  {old} → {new}"
                    else:
                        line = name
                    if len(line) > 66:
                        line = line[:63] + "..."
                    lines.append(line)
                if len(packages) > max_packages:
                    lines.append(
                        f"+{len(packages) - max_packages} more"
                    )
                self.packages_label.set_text("\n".join(lines))
            else:
                self.packages_label.set_text("No pending package updates")
        else:
            self.packages_label.set_text("")
        omarchy_text = " ".join(
            str(data.get("omarchy") or "").split()
        )
        self.omarchy_label.set_text(
            omarchy_text or "Omarchy update status unavailable"
        )
        if checked:
            self.footer.set_text(
                "Checked " + time.strftime(
                    "%H:%M", time.localtime(checked)
                )
            )
        else:
            self.footer.set_text("Not checked yet")
        if error:
            self.footer.set_text(
                self.footer.get_text() + " · check incomplete"
            )

    def destroy(self):
        self._destroyed = True
        if self._timer_id is not None:
            try:
                GLib.source_remove(self._timer_id)
            except Exception:
                pass
            self._timer_id = None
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
        if any(
            bubble.get("pressed") or bubble.get("resizing")
            for bubble in enabled_bubbles
        ):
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
            "resizing": False,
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
        width = height = 0
        size_getter = getattr(bubble["card"], "bubble_size", None)
        if callable(size_getter):
            try:
                width, height = size_getter()
            except Exception:
                width = height = 0
        if width <= 10 or height <= 10:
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

    def _snap_enabled(self):
        return bool(self.app.config.get("snap_enabled", False))

    def _snap_point(self, bubble, x, y):
        try:
            grid = float(
                self.app.config.get("snap_grid_size", SNAP_GRID_DEFAULT)
            )
        except (TypeError, ValueError):
            grid = float(SNAP_GRID_DEFAULT)
        grid = max(1.0, grid)
        if self.app.config.get("snap_centers", False):
            center_x = float(x) + bubble["w"] / 2.0
            center_y = float(y) + bubble["h"] / 2.0
            x = round(center_x / grid) * grid - bubble["w"] / 2.0
            y = round(center_y / grid) * grid - bubble["h"] / 2.0
        else:
            x = round(float(x) / grid) * grid
            y = round(float(y) / grid) * grid
        x = float(round(x))
        y = float(round(y))
        return self._clamp(bubble, x, y)

    def _snap_bubble(self, bubble):
        if not self._snap_enabled():
            return
        x, y = self._snap_point(bubble, bubble["x"], bubble["y"])
        bubble["x"], bubble["y"] = x, y
        bubble["vx"] = 0.0
        bubble["vy"] = 0.0
        self._apply(bubble, force=True)

    def snap_all(self):
        if not self._snap_enabled():
            return
        for bubble in self.bubbles:
            if not bubble.get("enabled", True):
                continue
            if (
                bubble.get("pressed")
                or bubble.get("dragging")
                or bubble.get("resizing")
            ):
                continue
            self._snap_bubble(bubble)
        self._reset_rest()

    def initialize(self):
        if self.initialized:
            return True
        for bubble in self.bubbles:
            width, height = self._measure(bubble)
            if width <= 10 or height <= 10:
                return False
        left_columns = (
            (
                self.initial_left,
                (
                    ("weather", 0.0),
                    ("touch", 384.0),
                    ("sensors", 598.0),
                    ("pomodoro", 840.0),
                    ("notes", 1057.0),
                ),
            ),
            (
                self.initial_left + 618.0,
                (
                    ("status", 0.0),
                    ("currency", 284.0),
                    ("calendar", 553.0),
                    ("network", 823.0),
                    ("mixer", 1082.0),
                    ("stopwatch", 1282.0),
                ),
            ),
        )
        right_columns = (
            (
                self.width - 640.0 - self.initial_right,
                (
                    ("disk", 0.0),
                    ("battery", 427.0),
                    ("media", 724.0),
                    ("apps", 954.0),
                    ("matrix", 1156.0),
                ),
            ),
            (
                self.width - self.initial_right,
                (
                    ("clock", 0.0),
                    ("deepseek", 639.0),
                    ("youtube", 810.0),
                    ("updates", 1001.0),
                    ("todo", 1254.0),
                ),
            ),
        )
        layout = {}
        for left_x, entries in left_columns:
            for key, offset in entries:
                bubble = self.by_key.get(key)
                if bubble is None:
                    continue
                layout[key] = (
                    float(left_x),
                    self.initial_top + float(offset),
                )
        for right_x, entries in right_columns:
            for key, offset in entries:
                bubble = self.by_key.get(key)
                if bubble is None:
                    continue
                layout[key] = (
                    float(right_x - bubble["w"]),
                    self.initial_top + float(offset),
                )
        for bubble in self.bubbles:
            key = bubble["key"]
            width = bubble["w"]
            height = bubble["h"]
            if key in layout:
                x, y = layout[key]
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
        if (
            bubble.get("dragging")
            or bubble.get("pressed")
            or bubble.get("resizing")
        ):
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
            for bubble in self.bubbles:
                if bubble.get("resizing"):
                    self._finish_resize(bubble)
            return False
        resized = False
        for bubble in self.bubbles:
            bubble["pressed"] = False
            if bubble.get("resizing"):
                self._finish_resize(bubble)
                resized = True
        self._stop_button_monitor()
        if resized:
            self.wake()
            self.app.ensure_animation()
        return False

    def _finish_resize(self, bubble):
        if not bubble.get("resizing"):
            return
        bubble["resizing"] = False
        bubble["vx"] = 0.0
        bubble["vy"] = 0.0
        finish = getattr(bubble["card"], "finish_resize", None)
        if callable(finish):
            try:
                finish()
            except Exception:
                LOGGER.exception("Could not finish widget resize")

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
            self._snap_bubble(bubble)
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
            if (a["dragging"] or a.get("pressed") or a.get("resizing"))
            else 1.0 / a["mass"]
        )
        inv_b = (
            0.0
            if (b["dragging"] or b.get("pressed") or b.get("resizing"))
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
                or bubble.get("resizing")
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
            if bubble.get("resizing"):
                bubble["vx"] = 0.0
                bubble["vy"] = 0.0
                resize_motion = getattr(
                    bubble["card"], "resize_motion", None
                )
                if cursor_position is not None and callable(resize_motion):
                    try:
                        resize_motion(
                            cursor_position[0], cursor_position[1]
                        )
                    except Exception:
                        LOGGER.exception("Could not resize widget")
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
                    x, y = self._clamp(bubble, float(x), float(y))
                    if self._snap_enabled():
                        x, y = self._snap_point(bubble, x, y)
                    bubble["x"], bubble["y"] = x, y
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
                bubble.get("pressed")
                or bubble["dragging"]
                or bubble.get("resizing")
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
                            if self._snap_enabled():
                                self.snap_all()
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
            if bubble.get("resizing"):
                return True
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
        self.todos = read_todos()
        self.todo_refresh_scheduled = False
        self.notes = read_notes()
        self.notes_refresh_scheduled = False
        self.records = {}
        self.fields = {}
        self.controls = {}
        self.custom_panels = {}
        self.shared_card_controls = {}
        self.any_desktop_visible = True
        self.animation_timer_id = None
        self.visibility_timer_id = None
        self.config_save_timer_id = None
        self.control_socket = None
        self.control_watch_id = None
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
        self._start_control_server()

    def _start_control_server(self):
        try:
            if CONTROL_SOCKET_PATH.exists():
                CONTROL_SOCKET_PATH.unlink()
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            sock.bind(str(CONTROL_SOCKET_PATH))
            os.chmod(CONTROL_SOCKET_PATH, 0o600)
            sock.setblocking(False)
            self.control_socket = sock
            self.control_watch_id = GLib.io_add_watch(
                sock.fileno(),
                GLib.IO_IN,
                self._on_control_socket,
            )
        except Exception:
            LOGGER.exception("Could not start widget control socket")

    def _on_control_socket(self, _fd, _condition):
        if self.control_socket is None:
            return False
        try:
            data, _address = self.control_socket.recvfrom(4096)
        except BlockingIOError:
            return True
        except OSError:
            LOGGER.exception("Could not read widget control command")
            return True
        command = data.decode("utf-8", "replace").strip()
        if command:
            try:
                self._handle_control_command(command)
            except Exception:
                LOGGER.exception("Widget control command failed: %s", command)
        return True

    def _handle_control_command(self, command):
        parts = command.split(None, 1)
        if not parts:
            return
        action = parts[0].lower()
        argument = parts[1].strip() if len(parts) > 1 else ""
        if action == "toggle-bubbles":
            self.set_bubbles_enabled(not self._bubbles_enabled())
        elif action == "next-preset":
            self.cycle_widget_state()
        elif action == "open-options":
            self.show_control_options(argument or "widgets")
        elif action == "restore-preset" and argument:
            self.restore_widget_state(argument)
        else:
            LOGGER.warning("Unknown widget control command: %s", command)

    def cycle_widget_state(self):
        states = read_saved_states()
        if not states:
            return False
        names = sorted(states)
        current = str(self.config.get("active_preset") or "")
        if current in names:
            index = (names.index(current) + 1) % len(names)
        else:
            index = 0
        self.restore_widget_state(names[index])
        return True

    def show_control_options(self, tab_key="widgets"):
        if not self.controls:
            return False
        control = next(iter(self.controls.values()))
        self._close_matrix_menus()
        self._close_clock_menus()
        self._close_widget_custom_panels()
        anchor = self._control_gear_anchor(control)
        panel = control.get("options_window")
        if panel is None:
            panel = self._create_options_window(control)
            control["options_window"] = panel
        self._clear_pending_delete(control)
        self._sync_option_widgets()
        self._set_menu_anchor(
            panel, control["monitor"], anchor
        )
        panel.show_all()
        self._refresh_presets_list(control)
        if tab_key not in control.get("tab_buttons", {}):
            tab_key = "widgets"
        self._select_options_tab(control, tab_key)
        self._update_gear_state(control)
        return True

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
        matrix = MatrixCard(self, monitor)
        battery = BatteryCard(self, monitor)
        youtube = YouTubeCard(self, monitor)
        todo = TodoCard(self, monitor)
        clock = ClockCard(self, monitor)
        network = NetworkCard(self, monitor)
        media = MediaCard(self, monitor)
        pomodoro = PomodoroCard(self, monitor)
        mixer = MixerCard(self, monitor)
        notes = NotesCard(self, monitor)
        touch = TouchCard(self, monitor)
        sensors = SensorsCard(self, monitor)
        stopwatch = StopwatchCard(self, monitor)
        updates = UpdatesCard(self, monitor)
        self.records[key] = {
            "weather": weather,
            "status": status,
            "currency": currency,
            "deepseek": deepseek,
            "disk": disk,
            "apps": apps,
            "calendar": calendar_card,
            "matrix": matrix,
            "battery": battery,
            "youtube": youtube,
            "todo": todo,
            "clock": clock,
            "network": network,
            "media": media,
            "pomodoro": pomodoro,
            "mixer": mixer,
            "notes": notes,
            "touch": touch,
            "sensors": sensors,
            "stopwatch": stopwatch,
            "updates": updates,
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
            ("matrix", matrix),
            ("battery", battery),
            ("youtube", youtube),
            ("todo", todo),
            ("clock", clock),
            ("network", network),
            ("media", media),
            ("pomodoro", pomodoro),
            ("mixer", mixer),
            ("notes", notes),
            ("touch", touch),
            ("sensors", sensors),
            ("stopwatch", stopwatch),
            ("updates", updates),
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
        if not any_visible:
            self._close_clock_menus()
            self._close_widget_custom_panels()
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
        show_window = bool(visible)
        if (
            self.config.get(
                "widget_controls_position",
                CONTROL_BAR_POSITION_DEFAULT,
            )
            == "waybar"
        ):
            show_window = False
        try:
            if show_window:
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
        for record in self.records.values():
            card = record.get("matrix")
            if card is not None and card.should_animate():
                return True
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
        if self._widget_visible("network"):
            for record in self.records.values():
                card = record.get("network")
                if card is not None:
                    card.sample_now()
        if self._widget_visible("media"):
            for record in self.records.values():
                card = record.get("media")
                if card is not None:
                    card.request_refresh()
        if self._widget_visible("mixer"):
            for record in self.records.values():
                card = record.get("mixer")
                if card is not None:
                    card.request_refresh()

    def set_matrix_size(self, width, height, persist: bool = True):
        try:
            width = int(round(float(width)))
            height = int(round(float(height)))
        except (TypeError, ValueError):
            return
        width = min(MATRIX_MAX_WIDTH, max(MATRIX_MIN_WIDTH, width))
        height = min(MATRIX_MAX_HEIGHT, max(MATRIX_MIN_HEIGHT, height))
        changed = (
            self.config.get("matrix_width") != width
            or self.config.get("matrix_height") != height
        )
        self.config["matrix_width"] = width
        self.config["matrix_height"] = height
        for record in self.records.values():
            card = record.get("matrix")
            if card is not None:
                card.set_size(width, height)
        if persist and changed:
            self._schedule_save_config()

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
        elif key == "matrix":
            for record in self.records.values():
                card = record.get("matrix")
                if card is not None:
                    card.reset_rain()
        elif key == "todo":
            self.reload_todos()
        elif key == "network":
            for record in self.records.values():
                card = record.get("network")
                if card is not None:
                    card.sample_now()
        elif key == "media":
            for record in self.records.values():
                card = record.get("media")
                if card is not None:
                    card.request_refresh()
        elif key == "pomodoro":
            for record in self.records.values():
                card = record.get("pomodoro")
                if card is not None:
                    card.reset_timer()
        elif key == "mixer":
            for record in self.records.values():
                card = record.get("mixer")
                if card is not None:
                    card.request_refresh()
        elif key == "notes":
            self.reload_notes()
        elif key == "touch":
            for record in self.records.values():
                card = record.get("touch")
                if card is not None:
                    card.refresh()
        elif key == "sensors":
            for record in self.records.values():
                card = record.get("sensors")
                if card is not None:
                    card.request_refresh()
        elif key == "stopwatch":
            for record in self.records.values():
                card = record.get("stopwatch")
                if card is not None:
                    card.reset()
        elif key == "updates":
            for record in self.records.values():
                card = record.get("updates")
                if card is not None:
                    card.request_refresh()
        else:
            return
        LOGGER.info("Requested update for %s widget", key)

    def get_todo(self, todo_id):
        for item in self.todos:
            if int(item.get("id", 0)) == int(todo_id):
                return item
        return None

    def add_todo(self, text):
        text = str(text or "").strip()
        if not text:
            return False
        next_id = max(
            (int(item.get("id", 0)) for item in self.todos), default=0
        ) + 1
        self.todos.append(
            {
                "id": next_id,
                "text": text[:200],
                "done": False,
                "priority": "none",
                "due": "",
            }
        )
        self._todos_changed()
        return True

    def set_todo_text(self, todo_id, text):
        item = self.get_todo(todo_id)
        if item is None:
            return False
        text = str(text or "").strip()
        if not text:
            return False
        if item.get("text") == text:
            return False
        item["text"] = text[:200]
        write_todos(self.todos)
        return True

    def set_todo_priority(self, todo_id, priority):
        if priority not in TODO_PRIORITY_VALUES:
            return False
        item = self.get_todo(todo_id)
        if item is None:
            return False
        if item.get("priority", "none") == priority:
            return False
        item["priority"] = priority
        self._todos_changed()
        return True

    def set_todo_due(self, todo_id, due_value):
        normalized = _normalize_due_date(due_value)
        if normalized is None:
            return False
        item = self.get_todo(todo_id)
        if item is None:
            return False
        if item.get("due", "") == normalized:
            return False
        item["due"] = normalized
        self._todos_changed()
        return True

    def set_todo_done(self, todo_id, done):
        item = self.get_todo(todo_id)
        if item is None:
            return False
        done = bool(done)
        if bool(item.get("done", False)) == done:
            return False
        item["done"] = done
        self._todos_changed()
        return True

    def delete_todo(self, todo_id):
        original = len(self.todos)
        self.todos = [
            item
            for item in self.todos
            if int(item.get("id", 0)) != int(todo_id)
        ]
        if len(self.todos) == original:
            return False
        self._todos_changed()
        return True

    def _todos_changed(self):
        write_todos(self.todos)
        self._schedule_todo_refresh()

    def _schedule_todo_refresh(self):
        if self.todo_refresh_scheduled:
            return
        self.todo_refresh_scheduled = True
        GLib.idle_add(self._run_todo_refresh)

    def _run_todo_refresh(self):
        self.todo_refresh_scheduled = False
        self._refresh_todo_cards()
        return False

    def _refresh_todo_cards(self):
        for record in self.records.values():
            card = record.get("todo")
            if card is not None:
                card.render()
            calendar_card = record.get("calendar")
            if calendar_card is not None:
                calendar_card.refresh_calendar()

    def reload_todos(self):
        self.todos = read_todos()
        self._refresh_todo_cards()
        LOGGER.info("Reloaded to do list")

    def get_note(self, note_id):
        for note in self.notes:
            if int(note.get("id", 0)) == int(note_id):
                return note
        return None

    def add_note(self, title="Untitled", body=""):
        next_id = max(
            (int(note.get("id", 0)) for note in self.notes), default=0
        ) + 1
        now = time.time()
        title_text = str(title or "").strip() or "Untitled"
        if title_text == "Untitled":
            existing = {
                str(item.get("title") or "").casefold()
                for item in self.notes
            }
            candidate = "Untitled"
            index = 2
            while candidate.casefold() in existing:
                candidate = f"Untitled {index}"
                index += 1
            title_text = candidate
        note = {
            "id": next_id,
            "title": title_text[:200],
            "body": str(body or "")[:20000],
            "created": now,
            "updated": now,
        }
        self.notes.append(note)
        self._notes_changed()
        return next_id

    def update_note(
        self, note_id, title=None, body=None, persist=False
    ):
        note = self.get_note(note_id)
        if note is None:
            return False
        changed = False
        if title is not None:
            title_text = str(title).strip()[:200] or "Untitled"
            if note.get("title") != title_text:
                note["title"] = title_text
                changed = True
        if body is not None:
            body_text = str(body)[:20000]
            if note.get("body") != body_text:
                note["body"] = body_text
                changed = True
        if changed:
            note["updated"] = time.time()
            if persist:
                self._notes_changed()
        return changed

    def delete_note(self, note_id):
        original = len(self.notes)
        self.notes = [
            note
            for note in self.notes
            if int(note.get("id", 0)) != int(note_id)
        ]
        if len(self.notes) == original:
            return False
        self._notes_changed()
        return True

    def save_notes_now(self):
        if write_notes(self.notes):
            LOGGER.info("Saved notes")
            return True
        return False

    def _notes_changed(self):
        write_notes(self.notes)
        self._schedule_notes_refresh()

    def _schedule_notes_refresh(self):
        if self.notes_refresh_scheduled:
            return
        self.notes_refresh_scheduled = True
        GLib.idle_add(self._run_notes_refresh)

    def _run_notes_refresh(self):
        self.notes_refresh_scheduled = False
        self._refresh_note_cards()
        return False

    def _refresh_note_cards(self):
        for record in self.records.values():
            card = record.get("notes")
            if card is not None:
                card.render()

    def reload_notes(self):
        self.notes = read_notes()
        self._refresh_note_cards()
        LOGGER.info("Reloaded notes")

    def refresh_bubble_geometry(self):
        for field in self.fields.values():
            for bubble in field.bubbles:
                width, height = field._measure(bubble)
                if width <= 10 or height <= 10:
                    continue
                x, y = field._clamp(bubble, bubble["x"], bubble["y"])
                if x != bubble["x"] or y != bubble["y"]:
                    bubble["x"] = x
                    bubble["y"] = y
                    field._apply(bubble, force=True)
            field._reset_rest()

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
            "snap_enabled": bool(
                self.config.get("snap_enabled", False)
            ),
            "snap_centers": bool(
                self.config.get("snap_centers", False)
            ),
            "snap_grid_size": int(
                self.config.get("snap_grid_size", SNAP_GRID_DEFAULT)
            ),
            "widget_visibility": {
                key: self._widget_visible(key)
                for key, _label in WIDGET_OPTIONS
            },
            "matrix_width": int(
                self.config.get("matrix_width", MATRIX_DEFAULT_WIDTH)
            ),
            "matrix_height": int(
                self.config.get("matrix_height", MATRIX_DEFAULT_HEIGHT)
            ),
            "matrix_color": str(
                self.config.get("matrix_color", "theme")
            ),
            "clock_color": str(
                self.config.get("clock_color", "theme")
            ),
            "clock_zone_mode": str(
                self.config.get("clock_zone_mode", "local")
            ),
            "clock_layout": str(
                self.config.get("clock_layout", "horizontal")
            ),
            "clock_numerals": str(
                self.config.get("clock_numerals", "arabic")
            ),
            "clock_show_labels": bool(
                self.config.get("clock_show_labels", True)
            ),
            "clock_show_date": bool(
                self.config.get("clock_show_date", False)
            ),
            "clock_face_fill": bool(
                self.config.get("clock_face_fill", True)
            ),
            "clock_show_ticks": bool(
                self.config.get("clock_show_ticks", True)
            ),
            "clock_show_seconds": bool(
                self.config.get("clock_show_seconds", True)
            ),
            "clock_smooth_seconds": bool(
                self.config.get("clock_smooth_seconds", True)
            ),
        }
        for (
            key,
            _label,
            lower,
            upper,
            _step,
            _digits,
            _unit,
        ) in MATRIX_OPTION_DEFS:
            try:
                value = float(
                    self.config.get(key, DEFAULT_CONFIG.get(key, lower))
                )
            except (TypeError, ValueError):
                value = float(DEFAULT_CONFIG.get(key, lower))
            settings[key] = min(upper, max(lower, value))
        for (
            key,
            _label,
            lower,
            upper,
            _step,
            _digits,
            _unit,
        ) in CLOCK_OPTION_DEFS:
            try:
                value = float(
                    self.config.get(key, DEFAULT_CONFIG.get(key, lower))
                )
            except (TypeError, ValueError):
                value = float(DEFAULT_CONFIG.get(key, lower))
            value = min(upper, max(lower, value))
            settings[key] = (
                int(round(value)) if key == "clock_size" else value
            )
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
        for option_key, *_definition in WIDGET_CUSTOM_NUMERIC_OPTIONS:
            settings[option_key] = {
                widget_key: self._widget_custom_numeric(
                    option_key, widget_key
                )
                for widget_key, _label in WIDGET_OPTIONS
            }
        for option_key in WIDGET_CUSTOM_BOOL_OPTIONS:
            settings[option_key] = {
                widget_key: bool(
                    self.config.get(option_key, {}).get(
                        widget_key,
                        WIDGET_CUSTOM_BOOL_DEFAULTS[option_key][
                            widget_key
                        ],
                    )
                )
                for widget_key, _label in WIDGET_OPTIONS
            }
        settings["widget_accent"] = {
            widget_key: resolve_widget_accent(
                self.colors, self.config, widget_key
            )
            if self.config.get("widget_accent", {}).get(widget_key)
            not in (None, "theme")
            else "theme"
            for widget_key, _label in WIDGET_OPTIONS
        }
        for option_key in WIDGET_SPECIFIC_BOOL_OPTIONS:
            settings[option_key] = bool(
                self.config.get(option_key, True)
            )
        for option_key, default in WIDGET_SPECIFIC_CHOICE_OPTIONS:
            value = self.config.get(option_key, default)
            if option_key == "battery_history_interval":
                if value not in BATTERY_HISTORY_VALUES:
                    value = default
            settings[option_key] = value
        for (
            option_key,
            _label,
            lower,
            upper,
            _step,
            digits,
            default,
            _unit,
        ) in WIDGET_SPECIFIC_NUMERIC_OPTIONS:
            try:
                value = float(self.config.get(option_key, default))
            except (TypeError, ValueError):
                value = float(default)
            value = min(float(upper), max(float(lower), value))
            settings[option_key] = (
                int(round(value))
                if int(digits) == 0
                else round(value, int(digits))
            )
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
        if self.config.get("active_preset") == name:
            self.config["active_preset"] = ""
            self._schedule_save_config()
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
        self._position_control_window(control)

    def _position_control_window(self, control):
        window = control.get("window")
        monitor = control.get("monitor")
        if window is None or monitor is None:
            return
        mode = str(
            self.config.get(
                "widget_controls_position",
                CONTROL_BAR_POSITION_DEFAULT,
            )
        )
        if mode not in CONTROL_BAR_POSITION_VALUES:
            mode = CONTROL_BAR_POSITION_DEFAULT
        for edge in (
            GtkLayerShell.Edge.TOP,
            GtkLayerShell.Edge.BOTTOM,
            GtkLayerShell.Edge.LEFT,
            GtkLayerShell.Edge.RIGHT,
        ):
            GtkLayerShell.set_anchor(window, edge, False)
        if mode == "waybar":
            if window.get_visible():
                window.hide()
            return
        width = max(210, int(control.get("width", 210)))
        geometry = monitor.get_geometry()
        screen_width = float(geometry.width)
        screen_height = float(geometry.height)
        if mode == "top":
            anchors = (GtkLayerShell.Edge.TOP, GtkLayerShell.Edge.LEFT)
            margins = {
                GtkLayerShell.Edge.TOP: 34,
                GtkLayerShell.Edge.LEFT: max(
                    0, int((screen_width - width) / 2.0)
                ),
            }
        elif mode == "left":
            anchors = (GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.TOP)
            margins = {
                GtkLayerShell.Edge.LEFT: 20,
                GtkLayerShell.Edge.TOP: max(
                    0,
                    int((screen_height - CONTROL_BAR_HEIGHT) / 2.0),
                ),
            }
        elif mode == "right":
            anchors = (GtkLayerShell.Edge.RIGHT, GtkLayerShell.Edge.TOP)
            margins = {
                GtkLayerShell.Edge.RIGHT: 20,
                GtkLayerShell.Edge.TOP: max(
                    0,
                    int((screen_height - CONTROL_BAR_HEIGHT) / 2.0),
                ),
            }
        else:
            anchors = (
                GtkLayerShell.Edge.BOTTOM,
                GtkLayerShell.Edge.LEFT,
            )
            margins = {
                GtkLayerShell.Edge.BOTTOM: 20,
                GtkLayerShell.Edge.LEFT: max(
                    0, int((screen_width - width) / 2.0)
                ),
            }
        for edge in anchors:
            GtkLayerShell.set_anchor(window, edge, True)
        for edge in (
            GtkLayerShell.Edge.TOP,
            GtkLayerShell.Edge.BOTTOM,
            GtkLayerShell.Edge.LEFT,
            GtkLayerShell.Edge.RIGHT,
        ):
            GtkLayerShell.set_margin(
                window, edge, int(margins.get(edge, 0))
            )
        field = self.fields.get(monitor_key(monitor))
        visible = True if field is None else bool(field.monitor_visible)
        try:
            if visible:
                if not window.get_visible():
                    window.show_all()
            elif window.get_visible():
                window.hide()
        except Exception:
            LOGGER.exception("Could not position widget controls")

    def _control_window_origin(self, control):
        window = control.get("window")
        monitor = control.get("monitor")
        if window is None or monitor is None:
            return None
        mode = str(
            self.config.get(
                "widget_controls_position",
                CONTROL_BAR_POSITION_DEFAULT,
            )
        )
        if mode not in CONTROL_BAR_POSITION_VALUES or mode == "waybar":
            return None
        geometry = monitor.get_geometry()
        screen_width = float(geometry.width)
        screen_height = float(geometry.height)
        width = max(210, int(control.get("width", 210)))
        allocated_height = window.get_allocated_height()
        height = (
            float(allocated_height)
            if allocated_height and allocated_height > 1
            else float(CONTROL_BAR_HEIGHT)
        )
        if mode == "top":
            return (
                max(0.0, (screen_width - width) / 2.0),
                34.0,
            )
        if mode == "left":
            return (
                20.0,
                max(
                    0.0,
                    (screen_height - CONTROL_BAR_HEIGHT) / 2.0,
                ),
            )
        if mode == "right":
            return (
                max(0.0, screen_width - 20.0 - width),
                max(
                    0.0,
                    (screen_height - CONTROL_BAR_HEIGHT) / 2.0,
                ),
            )
        return (
            max(0.0, (screen_width - width) / 2.0),
            max(0.0, screen_height - 20.0 - height),
        )

    def _control_gear_anchor(self, control, button=None):
        origin = self._control_window_origin(control)
        if origin is None:
            return None
        source = button if button is not None else control.get("gear")
        return gear_anchor_rect(
            source,
            control.get("window"),
            origin[0],
            origin[1],
        )

    def _pointer_menu_anchor(self, monitor):
        geometry = monitor.get_geometry()
        position = hyprland_cursor_pos()
        if position is not None:
            x = float(position[0]) - float(geometry.x)
            y = float(position[1]) - float(geometry.y)
            if 0 <= x <= geometry.width and 0 <= y <= geometry.height:
                return (x, y, 1.0, 1.0)
        return (
            float(geometry.width) / 2.0,
            float(geometry.height) / 2.0,
            1.0,
            1.0,
        )

    def _card_gear_anchor(self, monitor, widget_key, button=None):
        record = self.records.get(monitor_key(monitor))
        card = record.get(widget_key) if record is not None else None
        return card_gear_anchor(card, button) if card is not None else None

    def _menu_window_size(self, window):
        try:
            _minimum, natural = window.get_preferred_size()
            width = float(natural.width)
            height = float(natural.height)
            if width > 1.0 and height > 1.0:
                return width, height
        except Exception:
            pass
        width = float(window.get_allocated_width())
        height = float(window.get_allocated_height())
        if width <= 1.0 or height <= 1.0:
            width, height = window.get_size()
        return max(1.0, float(width)), max(1.0, float(height))

    def _position_menu_window(self, window, monitor, anchor):
        if window is None or monitor is None:
            return
        if anchor is None:
            anchor = self._pointer_menu_anchor(monitor)
        width, height = self._menu_window_size(window)
        x, y = popup_menu_position(
            monitor, anchor, width, height
        )
        try:
            GtkLayerShell.set_anchor(
                window, GtkLayerShell.Edge.TOP, True
            )
            GtkLayerShell.set_anchor(
                window, GtkLayerShell.Edge.LEFT, True
            )
            GtkLayerShell.set_anchor(
                window, GtkLayerShell.Edge.BOTTOM, False
            )
            GtkLayerShell.set_anchor(
                window, GtkLayerShell.Edge.RIGHT, False
            )
            GtkLayerShell.set_margin(
                window, GtkLayerShell.Edge.LEFT, x
            )
            GtkLayerShell.set_margin(
                window, GtkLayerShell.Edge.TOP, y
            )
        except Exception:
            LOGGER.exception("Could not position widget menu")

    def _refine_menu_position(self, window):
        window._menu_refine_pending = False
        if not window.get_visible():
            return False
        monitor = getattr(window, "_menu_monitor", None)
        anchor = getattr(window, "_menu_anchor", None)
        if monitor is not None and anchor is not None:
            self._position_menu_window(window, monitor, anchor)
        return False

    def _schedule_menu_reposition(self, window):
        if getattr(window, "_menu_refine_pending", False):
            return
        window._menu_refine_pending = True
        GLib.idle_add(self._refine_menu_position, window)

    def _on_menu_size_allocate(self, window, allocation):
        anchor = getattr(window, "_menu_anchor", None)
        monitor = getattr(window, "_menu_monitor", None)
        if anchor is None or monitor is None:
            return
        size = (int(allocation.width), int(allocation.height))
        if getattr(window, "_menu_last_allocation", None) == size:
            return
        window._menu_last_allocation = size
        self._schedule_menu_reposition(window)

    def _install_menu_tracking(self, window):
        if window is None or getattr(
            window, "_menu_tracking_installed", False
        ):
            return
        window._menu_tracking_installed = True
        window.connect("size-allocate", self._on_menu_size_allocate)

    def _set_menu_anchor(self, window, monitor, anchor=None):
        if window is None:
            return
        self._install_menu_tracking(window)
        if anchor is None:
            anchor = self._pointer_menu_anchor(monitor)
        window._menu_monitor = monitor
        window._menu_anchor = anchor
        window._menu_last_allocation = None
        self._position_menu_window(window, monitor, anchor)
        self._schedule_menu_reposition(window)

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
            self.config["active_preset"] = name
            self._schedule_save_config()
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
        if "snap_enabled" in settings:
            self.config["snap_enabled"] = bool(
                settings["snap_enabled"]
            )
        if "snap_centers" in settings:
            self.config["snap_centers"] = bool(
                settings["snap_centers"]
            )
        if "snap_grid_size" in settings:
            try:
                snap_grid_size = int(
                    round(float(settings["snap_grid_size"]))
                )
            except (TypeError, ValueError):
                snap_grid_size = None
            if snap_grid_size is not None:
                self.config["snap_grid_size"] = min(
                    SNAP_GRID_MAX,
                    max(SNAP_GRID_MIN, snap_grid_size),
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
        for (
            key,
            _label,
            lower,
            upper,
            _step,
            _digits,
            _unit,
        ) in MATRIX_OPTION_DEFS:
            if key not in settings:
                continue
            try:
                value = float(settings[key])
            except (TypeError, ValueError):
                continue
            self.config[key] = min(upper, max(lower, value))
        saved_color = settings.get("matrix_color")
        if saved_color in MATRIX_COLOR_VALUES:
            self.config["matrix_color"] = saved_color
        for (
            key,
            _label,
            lower,
            upper,
            _step,
            _digits,
            _unit,
        ) in CLOCK_OPTION_DEFS:
            if key not in settings:
                continue
            try:
                value = float(settings[key])
            except (TypeError, ValueError):
                continue
            value = min(upper, max(lower, value))
            self.config[key] = (
                int(round(value)) if key == "clock_size" else value
            )
        saved_clock_color = settings.get("clock_color")
        if saved_clock_color in CLOCK_COLOR_VALUES:
            self.config["clock_color"] = saved_clock_color
        saved_clock_zone = settings.get("clock_zone_mode")
        if saved_clock_zone in CLOCK_ZONE_VALUES:
            self.config["clock_zone_mode"] = saved_clock_zone
        saved_clock_layout = settings.get("clock_layout")
        if saved_clock_layout in CLOCK_LAYOUT_VALUES:
            self.config["clock_layout"] = saved_clock_layout
        saved_clock_numerals = settings.get("clock_numerals")
        if saved_clock_numerals in CLOCK_NUMERAL_VALUES:
            self.config["clock_numerals"] = saved_clock_numerals
        for key in CLOCK_BOOL_OPTIONS:
            if key in settings:
                self.config[key] = bool(settings[key])
        for (
            option_key,
            _label,
            lower,
            upper,
            _step,
            digits,
            _unit,
        ) in WIDGET_CUSTOM_NUMERIC_OPTIONS:
            saved_map = settings.get(option_key)
            if not isinstance(saved_map, dict):
                continue
            target = self.config.setdefault(option_key, {})
            for widget_key, _widget_label in WIDGET_OPTIONS:
                default = WIDGET_CUSTOM_MAP_DEFAULTS[option_key][
                    widget_key
                ]
                raw = saved_map.get(
                    widget_key, target.get(widget_key, default)
                )
                try:
                    numeric = float(raw)
                except (TypeError, ValueError):
                    numeric = float(default)
                numeric = min(float(upper), max(float(lower), numeric))
                target[widget_key] = round(numeric, int(digits))
        for option_key in WIDGET_CUSTOM_BOOL_OPTIONS:
            saved_map = settings.get(option_key)
            if not isinstance(saved_map, dict):
                continue
            target = self.config.setdefault(option_key, {})
            for widget_key, _widget_label in WIDGET_OPTIONS:
                if widget_key in saved_map:
                    target[widget_key] = bool(saved_map[widget_key])
        saved_accents = settings.get("widget_accent")
        if isinstance(saved_accents, dict):
            target = self.config.setdefault("widget_accent", {})
            for widget_key, _widget_label in WIDGET_OPTIONS:
                if widget_key not in saved_accents:
                    continue
                value = saved_accents[widget_key]
                if value in WIDGET_ACCENT_VALUES:
                    target[widget_key] = value
        for option_key in WIDGET_SPECIFIC_BOOL_OPTIONS:
            if option_key in settings:
                self.config[option_key] = bool(settings[option_key])
        for option_key, default in WIDGET_SPECIFIC_CHOICE_OPTIONS:
            if option_key not in settings:
                continue
            value = settings[option_key]
            if option_key == "battery_history_interval":
                if value not in BATTERY_HISTORY_VALUES:
                    value = default
            self.config[option_key] = value
        for (
            option_key,
            _label,
            lower,
            upper,
            _step,
            digits,
            default,
            _unit,
        ) in WIDGET_SPECIFIC_NUMERIC_OPTIONS:
            if option_key not in settings:
                continue
            try:
                numeric = float(settings[option_key])
            except (TypeError, ValueError):
                numeric = float(default)
            numeric = min(float(upper), max(float(lower), numeric))
            self.config[option_key] = (
                int(round(numeric))
                if int(digits) == 0
                else round(numeric, int(digits))
            )
        if "top_process_count" in settings:
            self.system.top_n = int(self.config["top_process_count"])
            self.stats = self.system.sample()
            for record in self.records.values():
                record["status"].update(self.stats)
        if "deepseek_window_hours" in settings:
            self.deepseek.window_seconds = (
                int(self.config["deepseek_window_hours"]) * 3600
            )
            self.deepseek.request_fetch()
        if "disk_top_files" in settings:
            self.disk.top_n = int(self.config["disk_top_files"])
            self.disk.request_scan()
        for field in self.fields.values():
            field.apply_settings()
        self._apply_widget_visibility()
        self._apply_style(force=True)
        if "matrix_width" in settings and "matrix_height" in settings:
            self.set_matrix_size(
                settings["matrix_width"],
                settings["matrix_height"],
                persist=False,
            )
        if any(key in settings for key in MATRIX_OPTION_MAP) or (
            "matrix_color" in settings
        ):
            for record in self.records.values():
                card = record.get("matrix")
                if card is not None:
                    card.apply_config()
        clock_keys = set(CLOCK_OPTION_MAP) | set(CLOCK_BOOL_OPTIONS) | {
            "clock_color",
            "clock_zone_mode",
            "clock_layout",
            "clock_numerals",
        }
        if any(key in settings for key in clock_keys):
            for record in self.records.values():
                card = record.get("clock")
                if card is not None:
                    card.apply_config()
        for record in self.records.values():
            for card in record.values():
                apply = getattr(card, "apply_card_customization", None)
                if callable(apply):
                    apply()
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
        self.config["active_preset"] = name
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
            "snap_switch": None,
            "snap_center_switch": None,
            "snap_scale": None,
            "snap_value": None,
            "snap_now_button": None,
            "state_name_entry": None,
            "state_label": None,
            "tab_stack": None,
            "tab_buttons": {},
            "control_bar_buttons": {},
            "active_tab": "widgets",
            "custom_stack": None,
            "custom_picker_buttons": {},
            "custom_scales": {},
            "custom_values": {},
            "custom_switches": {},
            "custom_choice_buttons": {},
            "custom_color_buttons": {},
            "custom_widget": WIDGET_OPTIONS[0][0],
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

    def snap_all_widgets(self):
        if not self.config.get("snap_enabled", False):
            return
        for field in self.fields.values():
            if field.effect_enabled and not field.static:
                continue
            field.snap_all()
        self.sync_animation_timer()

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
                            apply = getattr(
                                card,
                                "apply_card_customization",
                                None,
                            )
                            if callable(apply):
                                apply()
                    elif window.get_visible():
                        window.hide()
                    if not visible:
                        self._hide_widget_custom_panel(widget_key)
                        close_menu = getattr(card, "close_menu", None)
                        if callable(close_menu):
                            close_menu()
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

    def _on_snap_switch_changed(self, switch, _pspec):
        if self._syncing_options:
            return
        enabled = bool(switch.get_active())
        if enabled == bool(self.config.get("snap_enabled", False)):
            return
        self.config["snap_enabled"] = enabled
        self._sync_option_widgets()
        self._save_config_now()
        LOGGER.info(
            "Snap grid %s", "enabled" if enabled else "disabled"
        )

    def _on_snap_center_switch_changed(self, switch, _pspec):
        if self._syncing_options:
            return
        centers = bool(switch.get_active())
        if centers == bool(self.config.get("snap_centers", False)):
            return
        self.config["snap_centers"] = centers
        self._sync_option_widgets()
        self._save_config_now()

    def _on_snap_size_changed(self, scale):
        if self._syncing_options:
            return
        try:
            size = int(round(float(scale.get_value())))
        except (TypeError, ValueError):
            return
        size = min(SNAP_GRID_MAX, max(SNAP_GRID_MIN, size))
        try:
            previous = int(
                self.config.get("snap_grid_size", SNAP_GRID_DEFAULT)
            )
        except (TypeError, ValueError):
            previous = SNAP_GRID_DEFAULT
        if size != previous:
            self.config["snap_grid_size"] = size
            self._schedule_save_config()
        self._sync_option_widgets()

    def _on_snap_now_clicked(self, _button):
        if self.config.get("snap_enabled", False):
            self.snap_all_widgets()

    def _on_control_bar_position_clicked(self, _button, value):
        if self._syncing_options:
            return
        if value not in CONTROL_BAR_POSITION_VALUES:
            return
        if self.config.get("widget_controls_position") == value:
            return
        self.config["widget_controls_position"] = value
        for control in self.controls.values():
            self._position_control_window(control)
        self._sync_option_widgets()
        self._save_config_now()
        LOGGER.info("Widget controls position set to %s", value)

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
            ("snap", "SNAP"),
            ("bar", "BAR"),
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

        snap_page = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=5
        )
        snap_page.pack_start(
            make_label("SNAP GRID", "options-section"),
            False,
            False,
            0,
        )
        snap_row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=8
        )
        snap_label = make_label("Snap to grid", "option-label")
        snap_label.set_hexpand(True)
        snap_switch = Gtk.Switch()
        snap_switch.set_active(
            bool(self.config.get("snap_enabled", False))
        )
        snap_switch.set_can_focus(False)
        snap_switch.set_tooltip_text(
            "Snap widgets to the grid while dragging and when bubbles settle"
        )
        snap_switch.get_style_context().add_class("option-switch")
        snap_switch.connect(
            "notify::active", self._on_snap_switch_changed
        )
        snap_row.pack_start(snap_label, True, True, 0)
        snap_row.pack_end(snap_switch, False, False, 0)
        snap_page.pack_start(snap_row, False, False, 0)
        control["snap_switch"] = snap_switch

        snap_size_row = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=1
        )
        snap_size_heading = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=8
        )
        snap_size_label = make_label("Grid size", "option-label")
        snap_size_label.set_hexpand(True)
        snap_size_value = make_label("", "option-value", xalign=1.0)
        snap_size_heading.pack_start(snap_size_label, True, True, 0)
        snap_size_heading.pack_end(snap_size_value, False, False, 0)
        snap_size = int(
            self.config.get("snap_grid_size", SNAP_GRID_DEFAULT)
        )
        snap_adjustment = Gtk.Adjustment(
            value=snap_size,
            lower=SNAP_GRID_MIN,
            upper=SNAP_GRID_MAX,
            step_increment=1,
            page_increment=10,
            page_size=0,
        )
        snap_scale = Gtk.Scale(
            orientation=Gtk.Orientation.HORIZONTAL,
            adjustment=snap_adjustment,
        )
        snap_scale.set_draw_value(False)
        snap_scale.set_digits(0)
        snap_scale.set_hexpand(True)
        snap_scale.set_can_focus(False)
        snap_scale.get_style_context().add_class("option-scale")
        snap_scale.connect(
            "value-changed", self._on_snap_size_changed
        )
        snap_size_value.set_text(f"{snap_size} px")
        snap_size_row.pack_start(snap_size_heading, False, False, 0)
        snap_size_row.pack_start(snap_scale, False, False, 0)
        snap_page.pack_start(snap_size_row, False, False, 0)
        control["snap_scale"] = snap_scale
        control["snap_value"] = snap_size_value

        snap_center_row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=8
        )
        snap_center_label = make_label(
            "Snap widget centers", "option-label"
        )
        snap_center_label.set_hexpand(True)
        snap_center_switch = Gtk.Switch()
        snap_center_switch.set_active(
            bool(self.config.get("snap_centers", False))
        )
        snap_center_switch.set_can_focus(False)
        snap_center_switch.set_tooltip_text(
            "Align widget centers instead of top-left corners"
        )
        snap_center_switch.get_style_context().add_class(
            "option-switch"
        )
        snap_center_switch.connect(
            "notify::active", self._on_snap_center_switch_changed
        )
        snap_center_row.pack_start(
            snap_center_label, True, True, 0
        )
        snap_center_row.pack_end(
            snap_center_switch, False, False, 0
        )
        snap_page.pack_start(snap_center_row, False, False, 0)
        control["snap_center_switch"] = snap_center_switch

        snap_now_button = Gtk.Button(label="Snap all widgets now")
        snap_now_button.set_relief(Gtk.ReliefStyle.NONE)
        snap_now_button.set_can_focus(False)
        snap_now_button.set_focus_on_click(False)
        snap_now_button.set_tooltip_text(
            "Align all visible widgets to the grid immediately"
        )
        snap_now_button.set_sensitive(
            bool(self.config.get("snap_enabled", False))
        )
        snap_now_button.get_style_context().add_class("state-btn")
        snap_now_button.connect(
            "clicked", self._on_snap_now_clicked
        )
        snap_page.pack_start(snap_now_button, False, False, 0)
        control["snap_now_button"] = snap_now_button
        snap_page.pack_start(
            make_label(
                "Top-left corners align unless centers are enabled.",
                "footer",
            ),
            False,
            False,
            0,
        )
        stack.add_named(snap_page, "snap")

        bar_page = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=5
        )
        bar_page.pack_start(
            make_label("CONTROL BAR POSITION", "options-section"),
            False,
            False,
            0,
        )
        bar_buttons = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=4
        )
        bar_buttons.set_homogeneous(True)
        control["control_bar_buttons"] = {}
        for position_value, position_label in CONTROL_BAR_POSITION_OPTIONS:
            button = Gtk.Button(label=position_label)
            button.set_relief(Gtk.ReliefStyle.NONE)
            button.set_can_focus(False)
            button.set_focus_on_click(False)
            button.set_tooltip_text(
                f"Place the global controls at the {position_label.lower()}"
                if position_value != "waybar"
                else "Move the global controls into the Waybar"
            )
            button.get_style_context().add_class("range-btn")
            button.connect(
                "clicked",
                self._on_control_bar_position_clicked,
                position_value,
            )
            bar_buttons.pack_start(button, True, True, 0)
            control["control_bar_buttons"][position_value] = button
        bar_page.pack_start(bar_buttons, False, False, 0)
        bar_hint = make_label(
            "Waybar mode hides the floating bar and shows the controls "
            "in Waybar instead.",
            "footer",
        )
        bar_hint.set_line_wrap(True)
        bar_hint.set_max_width_chars(44)
        bar_hint.set_justify(Gtk.Justification.LEFT)
        bar_page.pack_start(bar_hint, False, False, 0)
        stack.add_named(bar_page, "bar")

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

    def _widget_custom_bool_value(self, widget_key, setting):
        if setting in WIDGET_CUSTOM_BOOL_OPTIONS:
            mapping = self.config.get(setting)
            if isinstance(mapping, dict):
                return bool(
                    mapping.get(
                        widget_key,
                        WIDGET_CUSTOM_BOOL_DEFAULTS[setting][
                            widget_key
                        ],
                    )
                )
            return bool(
                WIDGET_CUSTOM_BOOL_DEFAULTS[setting][widget_key]
            )
        return bool(
            self.config.get(
                setting,
                WIDGET_SPECIFIC_BOOL_DEFAULTS.get(setting, True),
            )
        )

    def _format_custom_value(self, setting, value) -> str:
        if setting in WIDGET_CUSTOM_NUMERIC_MAP:
            definition = WIDGET_CUSTOM_NUMERIC_MAP[setting]
            digits = int(definition[5])
            unit = definition[6]
        else:
            definition = WIDGET_SPECIFIC_NUMERIC_MAP[setting]
            digits = int(definition[5])
            unit = definition[7]
        value = float(value)
        if unit == "%":
            return f"{value * 100.0:.1f}%"
        if unit == "px":
            return f"{value:.0f} px"
        if unit:
            return f"{value:.{digits}f}{unit}"
        return f"{value:.{digits}f}"

    def _build_widget_custom_page(
        self,
        control,
        widget_key,
        widget_label,
        include_heading=True,
    ):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        if include_heading:
            page.pack_start(
                make_label(widget_label.upper(), "options-section"),
                False,
                False,
                0,
            )

        def add_slider(setting, label_text):
            if setting in WIDGET_CUSTOM_NUMERIC_MAP:
                definition = WIDGET_CUSTOM_NUMERIC_MAP[setting]
                lower, upper = float(definition[2]), float(definition[3])
                step = float(definition[4])
                digits = int(definition[5])
                value = self._widget_custom_numeric(setting, widget_key)
            else:
                definition = WIDGET_SPECIFIC_NUMERIC_MAP[setting]
                lower, upper = float(definition[2]), float(definition[3])
                step = float(definition[4])
                digits = int(definition[5])
                default = float(definition[6])
                try:
                    value = float(
                        self.config.get(setting, default)
                    )
                except (TypeError, ValueError):
                    value = default
                value = min(upper, max(lower, value))
            row = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL, spacing=1
            )
            heading = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=8
            )
            name_label = make_label(label_text, "option-label")
            name_label.set_hexpand(True)
            value_label = make_label("", "option-value", xalign=1.0)
            heading.pack_start(name_label, True, True, 0)
            heading.pack_end(value_label, False, False, 0)
            adjustment = Gtk.Adjustment(
                value=value,
                lower=lower,
                upper=upper,
                step_increment=step,
                page_increment=max(
                    step, (upper - lower) / 10.0
                ),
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
            scale.connect(
                "value-changed",
                self._on_custom_scale_changed,
                widget_key,
                setting,
            )
            value_label.set_text(
                self._format_custom_value(setting, value)
            )
            row.pack_start(heading, False, False, 0)
            row.pack_start(scale, False, False, 0)
            page.pack_start(row, False, False, 0)
            control["custom_scales"][
                (widget_key, setting)
            ] = scale
            control["custom_values"][
                (widget_key, setting)
            ] = value_label

        def add_switch(setting, label_text):
            row = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=8
            )
            name_label = make_label(label_text, "option-label")
            name_label.set_hexpand(True)
            switch = Gtk.Switch()
            switch.set_active(
                self._widget_custom_bool_value(widget_key, setting)
            )
            switch.set_can_focus(False)
            switch.get_style_context().add_class("option-switch")
            switch.connect(
                "notify::active",
                self._on_custom_switch_changed,
                widget_key,
                setting,
            )
            row.pack_start(name_label, True, True, 0)
            row.pack_end(switch, False, False, 0)
            page.pack_start(row, False, False, 0)
            control["custom_switches"][
                (widget_key, setting)
            ] = switch

        page.pack_start(
            make_label("SIZE & APPEARANCE", "options-section"),
            False,
            False,
            0,
        )
        if widget_key not in ("matrix", "clock"):
            add_slider("widget_scale", "Scale")
            add_slider("widget_width_scale", "Width")
            add_slider("widget_opacity", "Opacity")
            add_slider("widget_font_scale", "Font scale")
        add_slider("widget_bg_opacity", "Card background")
        add_slider("widget_padding", "Padding")
        add_slider("widget_border_width", "Border width")
        add_slider("widget_radius", "Corner radius")

        if widget_key not in ("matrix", "clock"):
            color_row = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=6
            )
            color_label = make_label("Accent color", "option-label")
            color_label.set_hexpand(True)
            color_row.pack_start(color_label, True, True, 0)
            for (
                color_value,
                color_name,
                color_class,
            ) in WIDGET_ACCENT_OPTIONS:
                swatch = Gtk.Button()
                swatch.set_relief(Gtk.ReliefStyle.NONE)
                swatch.set_can_focus(False)
                swatch.set_focus_on_click(False)
                swatch.set_size_request(18, 18)
                swatch.set_tooltip_text(color_name)
                swatch.get_style_context().add_class("clock-swatch")
                swatch.get_style_context().add_class(color_class)
                swatch.connect(
                    "clicked",
                    self._on_custom_color_clicked,
                    widget_key,
                    color_value,
                )
                color_row.pack_start(swatch, False, False, 0)
                control["custom_color_buttons"][
                    (widget_key, color_value)
                ] = swatch
            page.pack_start(color_row, False, False, 0)

        page.pack_start(
            make_label("VISIBILITY", "options-section"),
            False,
            False,
            0,
        )
        add_switch("widget_show_header", "Show header")
        if widget_key in WIDGET_HAS_FOOTER:
            add_switch("widget_show_footer", "Show footer")

        specific = WIDGET_SPECIFIC_BY_WIDGET.get(widget_key, ())
        if specific:
            page.pack_start(
                make_label("CONTENT", "options-section"),
                False,
                False,
                0,
            )
            for setting in specific:
                if setting in WIDGET_SPECIFIC_BOOL_OPTIONS:
                    add_switch(
                        setting,
                        WIDGET_SPECIFIC_BOOL_LABELS.get(
                            setting, setting
                        ),
                    )
                elif setting in WIDGET_SPECIFIC_NUMERIC_MAP:
                    add_slider(
                        setting,
                        WIDGET_SPECIFIC_NUMERIC_MAP[setting][1],
                    )
                elif setting in WIDGET_SPECIFIC_CHOICE_LABELS:
                    choice_row = Gtk.Box(
                        orientation=Gtk.Orientation.VERTICAL,
                        spacing=2,
                    )
                    choice_row.pack_start(
                        make_label(
                            WIDGET_SPECIFIC_CHOICE_LABELS[setting],
                            "option-label",
                        ),
                        False,
                        False,
                        0,
                    )
                    button_row = Gtk.Box(
                        orientation=Gtk.Orientation.HORIZONTAL,
                        spacing=4,
                    )
                    current = self.config.get(
                        setting, BATTERY_HISTORY_DEFAULT
                    )
                    for (
                        value,
                        button_label,
                        _title,
                        _seconds,
                    ) in BATTERY_HISTORY_OPTIONS:
                        button = Gtk.Button(label=button_label)
                        button.set_relief(Gtk.ReliefStyle.NONE)
                        button.set_can_focus(False)
                        button.set_focus_on_click(False)
                        button.get_style_context().add_class(
                            "range-btn"
                        )
                        if value == current:
                            button.get_style_context().add_class(
                                "active"
                            )
                        button.connect(
                            "clicked",
                            self._on_custom_choice_clicked,
                            widget_key,
                            setting,
                            value,
                        )
                        button_row.pack_start(
                            button, False, False, 0
                        )
                        control["custom_choice_buttons"][
                            (widget_key, setting, value)
                        ] = button
                    choice_row.pack_start(
                        button_row, False, False, 0
                    )
                    page.pack_start(choice_row, False, False, 0)

        reset_button = Gtk.Button(label="Reset widget")
        reset_button.set_relief(Gtk.ReliefStyle.NONE)
        reset_button.set_can_focus(False)
        reset_button.set_focus_on_click(False)
        reset_button.get_style_context().add_class("state-btn")
        reset_button.connect(
            "clicked",
            self._on_custom_reset_clicked,
            widget_key,
        )
        reset_button.set_margin_top(4)
        page.pack_start(reset_button, False, False, 0)
        return page

    def _update_custom_picker(self, control):
        active = control.get("custom_widget", WIDGET_OPTIONS[0][0])
        for widget_key, button in control.get(
            "custom_picker_buttons", {}
        ).items():
            context = button.get_style_context()
            if widget_key == active:
                context.add_class("active")
            else:
                context.remove_class("active")
        stack = control.get("custom_stack")
        if stack is not None:
            stack.set_visible_child_name(active)

    def _on_custom_picker_clicked(self, _button, control, widget_key):
        control["custom_widget"] = widget_key
        self._update_custom_picker(control)

    def _on_custom_scale_changed(
        self, scale, widget_key, setting
    ):
        if self._syncing_options:
            return
        try:
            value = float(scale.get_value())
        except (TypeError, ValueError):
            return
        self.apply_widget_custom_setting(
            widget_key, setting, value
        )

    def _on_custom_switch_changed(
        self, switch, _pspec, widget_key, setting
    ):
        if self._syncing_options:
            return
        self.apply_widget_custom_setting(
            widget_key, setting, bool(switch.get_active())
        )

    def _on_custom_choice_clicked(
        self, _button, widget_key, setting, value
    ):
        if self._syncing_options:
            return
        self.apply_widget_custom_setting(
            widget_key, setting, value
        )

    def _on_custom_color_clicked(
        self, _button, widget_key, color_value
    ):
        if self._syncing_options:
            return
        self.apply_widget_custom_setting(
            widget_key, "widget_accent", color_value
        )

    def _on_custom_reset_clicked(self, _button, widget_key):
        self._reset_widget_customization(widget_key)
        self._sync_option_widgets()

    def _format_option_value(self, key: str, value: float) -> str:
        definition = BUBBLE_OPTION_MAP.get(key)
        digits = definition[5] if definition is not None else 2
        return f"{value:.{digits}f}"

    def _format_matrix_option_value(self, key: str, value: float) -> str:
        definition = MATRIX_OPTION_MAP.get(key)
        digits = definition[5] if definition is not None else 2
        unit = definition[6] if definition is not None else ""
        if unit == "%":
            return f"{value * 100.0:.1f}%"
        if unit == "x":
            return f"{value:.{digits}f}x"
        if unit == "px":
            return f"{value:.{digits}f} px"
        return f"{value:.{digits}f}"

    def _format_clock_option_value(self, key: str, value: float) -> str:
        definition = CLOCK_OPTION_MAP.get(key)
        digits = definition[5] if definition is not None else 2
        unit = definition[6] if definition is not None else ""
        if unit == "%":
            return f"{value * 100.0:.1f}%"
        if unit == "px":
            return f"{value:.{digits}f} px"
        return f"{value:.{digits}f}"

    def _sync_custom_controls(self, control):
        for (
            widget_key,
            setting,
        ), scale in control.get("custom_scales", {}).items():
            if setting in WIDGET_CUSTOM_NUMERIC_MAP:
                value = self._widget_custom_numeric(
                    setting, widget_key
                )
            else:
                definition = WIDGET_SPECIFIC_NUMERIC_MAP[setting]
                default = float(definition[6])
                try:
                    value = float(self.config.get(setting, default))
                except (TypeError, ValueError):
                    value = default
                value = min(
                    float(definition[3]),
                    max(float(definition[2]), value),
                )
            scale.set_value(value)
            label = control.get("custom_values", {}).get(
                (widget_key, setting)
            )
            if label is not None:
                label.set_text(self._format_custom_value(setting, value))
        for (
            widget_key,
            setting,
        ), switch in control.get("custom_switches", {}).items():
            switch.set_active(
                self._widget_custom_bool_value(widget_key, setting)
            )
        for (
            widget_key,
            setting,
            value,
        ), button in control.get(
            "custom_choice_buttons", {}
        ).items():
            current = self.config.get(setting, BATTERY_HISTORY_DEFAULT)
            context = button.get_style_context()
            if value == current:
                context.add_class("active")
            else:
                context.remove_class("active")
        accents = self.config.get("widget_accent", {})
        for (
            widget_key,
            color_value,
        ), button in control.get(
            "custom_color_buttons", {}
        ).items():
            current = (
                accents.get(widget_key, "theme")
                if isinstance(accents, dict)
                else "theme"
            )
            context = button.get_style_context()
            if color_value == current:
                context.add_class("active")
            else:
                context.remove_class("active")

    def _sync_custom_controls_safely(self, control):
        previous = self._syncing_options
        self._syncing_options = True
        try:
            self._sync_custom_controls(control)
        finally:
            self._syncing_options = previous

    def _create_widget_custom_panel(
        self, monitor, widget_key, widget_label
    ):
        window = create_top_center_window(
            monitor,
            f"omarchy-{widget_key}-options",
            430,
            86,
        )
        GtkLayerShell.set_keyboard_mode(
            window, GtkLayerShell.KeyboardMode.ON_DEMAND
        )
        window.set_accept_focus(True)
        menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        menu.get_style_context().add_class("options-panel")
        header = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=8
        )
        title = make_label(
            f"{widget_label.upper()} SETTINGS", "options-title"
        )
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        close = Gtk.Button(label="Close")
        close.set_relief(Gtk.ReliefStyle.NONE)
        close.set_can_focus(False)
        close.set_focus_on_click(False)
        close.get_style_context().add_class("option-close")
        close.connect(
            "clicked",
            lambda _button, key=widget_key: self._hide_widget_custom_panel(
                key
            ),
        )
        header.pack_end(close, False, False, 0)
        menu.pack_start(header, False, False, 0)
        controls = {
            "custom_scales": {},
            "custom_values": {},
            "custom_switches": {},
            "custom_choice_buttons": {},
            "custom_color_buttons": {},
        }
        page = self._build_widget_custom_page(
            controls,
            widget_key,
            widget_label,
            include_heading=False,
        )
        menu.pack_start(page, False, False, 0)
        window.add(menu)
        window.show_all()
        window.hide()
        panel_id = f"{monitor_key(monitor)}|{widget_key}"
        self.custom_panels[panel_id] = {
            "window": window,
            "controls": controls,
        }
        self._sync_custom_controls_safely(controls)
        return window

    def toggle_widget_custom_panel(
        self, widget_key, monitor, anchor_button=None
    ):
        panel_id = f"{monitor_key(monitor)}|{widget_key}"
        panel = self.custom_panels.get(panel_id)
        anchor = self._card_gear_anchor(
            monitor, widget_key, anchor_button
        )
        if panel is None:
            self._close_matrix_menus()
            self._close_clock_menus()
            self._close_widget_custom_panels()
            self.close_control_options()
            label = dict(WIDGET_OPTIONS).get(
                widget_key, widget_key.replace("_", " ").title()
            )
            self._create_widget_custom_panel(
                monitor, widget_key, label
            )
            panel = self.custom_panels[panel_id]
            self._sync_custom_controls_safely(panel["controls"])
            self._set_menu_anchor(
                panel["window"], monitor, anchor
            )
            panel["window"].show_all()
            return
        window = panel["window"]
        if window.get_visible():
            window.hide()
            return
        self._close_matrix_menus()
        self._close_clock_menus()
        self._close_widget_custom_panels(
            except_panel_id=panel_id
        )
        self.close_control_options()
        self._sync_custom_controls_safely(panel["controls"])
        self._set_menu_anchor(window, monitor, anchor)
        window.show_all()

    def _close_widget_custom_panels(self, except_panel_id=None):
        for panel_id, panel in self.custom_panels.items():
            if (
                except_panel_id is not None
                and panel_id == except_panel_id
            ):
                continue
            window = panel.get("window")
            if window is not None and window.get_visible():
                window.hide()

    def _hide_widget_custom_panel(self, widget_key):
        for panel_id, panel in self.custom_panels.items():
            if panel_id.rsplit("|", 1)[-1] != widget_key:
                continue
            window = panel.get("window")
            if window is not None and window.get_visible():
                window.hide()

    def _sync_option_widgets(self):
        self._syncing_options = True
        try:
            for control in self.controls.values():
                for widget_key, switch in control.get(
                    "widget_switches", {}
                ).items():
                    switch.set_active(self._widget_visible(widget_key))
                snap_switch = control.get("snap_switch")
                if snap_switch is not None:
                    snap_switch.set_active(
                        bool(self.config.get("snap_enabled", False))
                    )
                snap_center_switch = control.get(
                    "snap_center_switch"
                )
                if snap_center_switch is not None:
                    snap_center_switch.set_active(
                        bool(self.config.get("snap_centers", False))
                    )
                snap_scale = control.get("snap_scale")
                if snap_scale is not None:
                    try:
                        snap_size = int(
                            self.config.get(
                                "snap_grid_size", SNAP_GRID_DEFAULT
                            )
                        )
                    except (TypeError, ValueError):
                        snap_size = SNAP_GRID_DEFAULT
                    snap_scale.set_value(snap_size)
                    snap_value = control.get("snap_value")
                    if snap_value is not None:
                        snap_value.set_text(f"{snap_size} px")
                snap_now_button = control.get("snap_now_button")
                if snap_now_button is not None:
                    snap_now_button.set_sensitive(
                        bool(self.config.get("snap_enabled", False))
                    )
                current_control_position = self.config.get(
                    "widget_controls_position",
                    CONTROL_BAR_POSITION_DEFAULT,
                )
                for (
                    position_value,
                    button,
                ) in control.get("control_bar_buttons", {}).items():
                    context = button.get_style_context()
                    if position_value == current_control_position:
                        context.add_class("active")
                    else:
                        context.remove_class("active")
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
                self._sync_custom_controls(control)
            for panel in self.custom_panels.values():
                self._sync_custom_controls(panel.get("controls", {}))
            for controls in self.shared_card_controls.values():
                self._sync_custom_controls(controls)
            self._sync_matrix_menus()
            self._sync_clock_menus()
        finally:
            self._syncing_options = False

    def _sync_matrix_menus(self):
        for record in self.records.values():
            card = record.get("matrix")
            if card is not None and card.menu_popover is not None:
                card.sync_menu_controls()

    def _sync_clock_menus(self):
        for record in self.records.values():
            card = record.get("clock")
            if card is not None and card.menu_window is not None:
                card.sync_menu_controls()

    def _close_matrix_menus(self):
        for record in self.records.values():
            card = record.get("matrix")
            if card is None:
                continue
            popover = card.menu_popover
            if popover is not None and popover.get_visible():
                popover.popdown()

    def _close_clock_menus(self):
        for record in self.records.values():
            card = record.get("clock")
            if card is None:
                continue
            card.close_menu()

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
            value = round(min(1.0, max(0.30, float(value))), 3)
            if abs(value - self.opacity) < 1e-9:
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
        value = round(
            min(upper, max(lower, float(value))), definition[5]
        )
        self.config[key] = value
        for field in self.fields.values():
            field.apply_settings()
            if self._bubbles_enabled():
                field.wake()
        self.sync_animation_timer()
        self._sync_option_widgets()
        self._schedule_save_config()

    def apply_matrix_option(self, key: str, value: float):
        definition = MATRIX_OPTION_MAP.get(key)
        if definition is None:
            return
        lower, upper = definition[2], definition[3]
        value = round(
            min(upper, max(lower, float(value))), definition[5]
        )
        self.config[key] = value
        for record in self.records.values():
            card = record.get("matrix")
            if card is not None:
                card.config_changed(key)
        self._sync_matrix_menus()
        self._schedule_save_config()

    def apply_matrix_color(self, color_value: str):
        if color_value not in MATRIX_COLOR_VALUES:
            return
        self.config["matrix_color"] = color_value
        for record in self.records.values():
            card = record.get("matrix")
            if card is not None:
                card.config_changed("matrix_color")
        self._sync_matrix_menus()
        self._schedule_save_config()

    def apply_clock_option(self, key: str, value):
        if key in CLOCK_OPTION_MAP:
            definition = CLOCK_OPTION_MAP[key]
            try:
                numeric = float(value)
            except (TypeError, ValueError):
                return
            lower, upper = definition[2], definition[3]
            numeric = min(upper, max(lower, numeric))
            if key == "clock_size":
                value = int(round(numeric))
            else:
                value = round(numeric, definition[5])
            self.config[key] = value
        elif key == "clock_color":
            if value not in CLOCK_COLOR_VALUES:
                return
            self.config[key] = value
        elif key == "clock_zone_mode":
            if value not in CLOCK_ZONE_VALUES:
                return
            self.config[key] = value
        elif key == "clock_layout":
            if value not in CLOCK_LAYOUT_VALUES:
                return
            self.config[key] = value
        elif key == "clock_numerals":
            if value not in CLOCK_NUMERAL_VALUES:
                return
            self.config[key] = value
        elif key in CLOCK_BOOL_OPTIONS:
            self.config[key] = bool(value)
        else:
            return
        for record in self.records.values():
            card = record.get("clock")
            if card is not None:
                card.apply_config()
        self._sync_clock_menus()
        self._schedule_save_config()

    def _widget_custom_numeric(self, option_key, widget_key):
        definition = WIDGET_CUSTOM_NUMERIC_MAP[option_key]
        default = float(
            WIDGET_CUSTOM_MAP_DEFAULTS[option_key].get(
                widget_key, definition[2]
            )
        )
        values = self.config.get(option_key)
        value = (
            values.get(widget_key, default)
            if isinstance(values, dict)
            else default
        )
        try:
            value = float(value)
        except (TypeError, ValueError):
            value = default
        return min(float(definition[3]), max(float(definition[2]), value))

    def set_widget_resize(
        self, widget_key, scale, width_scale, persist=True
    ):
        scale_def = WIDGET_CUSTOM_NUMERIC_MAP["widget_scale"]
        width_def = WIDGET_CUSTOM_NUMERIC_MAP["widget_width_scale"]
        scale = min(
            float(scale_def[3]),
            max(float(scale_def[2]), float(scale)),
        )
        width_scale = min(
            float(width_def[3]),
            max(float(width_def[2]), float(width_scale)),
        )
        previous_scale = self._widget_custom_numeric(
            "widget_scale", widget_key
        )
        previous_width = self._widget_custom_numeric(
            "widget_width_scale", widget_key
        )
        scale = round(scale, 3)
        width_scale = round(width_scale, 3)
        if (
            abs(scale - previous_scale) < 0.0005
            and abs(width_scale - previous_width) < 0.0005
        ):
            return False
        self.config.setdefault("widget_scale", {})[widget_key] = scale
        self.config.setdefault("widget_width_scale", {})[
            widget_key
        ] = width_scale
        self._apply_widget_customization_change(widget_key)
        if persist:
            self._schedule_save_config()
        return True

    def apply_widget_custom_setting(self, widget_key, setting, value):
        changed = False
        if setting in WIDGET_CUSTOM_NUMERIC_MAP:
            definition = WIDGET_CUSTOM_NUMERIC_MAP[setting]
            try:
                numeric = float(value)
            except (TypeError, ValueError):
                return False
            numeric = min(
                float(definition[3]),
                max(float(definition[2]), numeric),
            )
            numeric = round(numeric, int(definition[5]))
            mapping = self.config.setdefault(setting, {})
            if mapping.get(widget_key) != numeric:
                mapping[widget_key] = numeric
                changed = True
        elif setting == "widget_accent":
            if value not in WIDGET_ACCENT_VALUES:
                return False
            mapping = self.config.setdefault("widget_accent", {})
            if mapping.get(widget_key) != value:
                mapping[widget_key] = value
                changed = True
        elif setting in WIDGET_CUSTOM_BOOL_OPTIONS:
            mapping = self.config.setdefault(setting, {})
            new_value = bool(value)
            if mapping.get(widget_key) != new_value:
                mapping[widget_key] = new_value
                changed = True
        elif setting in WIDGET_SPECIFIC_BOOL_OPTIONS:
            new_value = bool(value)
            if bool(self.config.get(setting, True)) != new_value:
                self.config[setting] = new_value
                changed = True
        elif setting == "battery_history_interval":
            if value not in BATTERY_HISTORY_VALUES:
                return False
            if self.config.get(setting) != value:
                self.config[setting] = value
                changed = True
        elif setting in WIDGET_SPECIFIC_NUMERIC_MAP:
            definition = WIDGET_SPECIFIC_NUMERIC_MAP[setting]
            try:
                numeric = float(value)
            except (TypeError, ValueError):
                return False
            numeric = min(
                float(definition[3]),
                max(float(definition[2]), numeric),
            )
            if int(definition[5]) == 0:
                numeric = int(round(numeric))
            else:
                numeric = round(numeric, int(definition[5]))
            if self.config.get(setting) != numeric:
                self.config[setting] = numeric
                changed = True
        else:
            return False
        if not changed:
            return False
        if setting == "top_process_count":
            self.system.top_n = int(self.config["top_process_count"])
            self.stats = self.system.sample()
            for record in self.records.values():
                record["status"].update(self.stats)
        elif setting == "deepseek_window_hours":
            self.deepseek.window_seconds = (
                int(self.config["deepseek_window_hours"]) * 3600
            )
            self.deepseek.request_fetch()
        elif setting == "disk_top_files":
            self.disk.top_n = int(self.config["disk_top_files"])
            self.disk.request_scan()
        self._apply_widget_customization_change(widget_key)
        self._schedule_save_config()
        return True

    def _reset_widget_customization(self, widget_key):
        for option_key, defaults in WIDGET_CUSTOM_MAP_DEFAULTS.items():
            mapping = self.config.setdefault(option_key, {})
            mapping[widget_key] = defaults[widget_key]
        for option_key, defaults in WIDGET_CUSTOM_BOOL_DEFAULTS.items():
            mapping = self.config.setdefault(option_key, {})
            mapping[widget_key] = defaults[widget_key]
        accents = self.config.setdefault("widget_accent", {})
        accents[widget_key] = "theme"
        for setting in WIDGET_SPECIFIC_BY_WIDGET.get(widget_key, ()):
            if setting in WIDGET_SPECIFIC_BOOL_OPTIONS:
                self.config[setting] = WIDGET_SPECIFIC_BOOL_DEFAULTS.get(
                    setting, True
                )
            elif setting in WIDGET_SPECIFIC_NUMERIC_MAP:
                self.config[setting] = WIDGET_SPECIFIC_NUMERIC_MAP[
                    setting
                ][6]
            elif setting in WIDGET_SPECIFIC_CHOICE_LABELS:
                self.config[
                    setting
                ] = BATTERY_HISTORY_DEFAULT
        if widget_key == "status":
            self.system.top_n = int(self.config["top_process_count"])
            self.stats = self.system.sample()
            for record in self.records.values():
                record["status"].update(self.stats)
        elif widget_key == "deepseek":
            self.deepseek.window_seconds = (
                int(self.config["deepseek_window_hours"]) * 3600
            )
            self.deepseek.request_fetch()
        elif widget_key == "disk":
            self.disk.top_n = int(self.config["disk_top_files"])
            self.disk.request_scan()
        self._apply_widget_customization_change(widget_key)
        self._sync_option_widgets()
        self._schedule_save_config()

    def _apply_widget_customization_change(self, widget_key=None):
        self._apply_style(force=True)
        for record in self.records.values():
            for key, card in record.items():
                if widget_key is not None and key != widget_key:
                    continue
                apply = getattr(card, "apply_card_customization", None)
                if not callable(apply):
                    continue
                try:
                    apply()
                except Exception:
                    LOGGER.exception(
                        "Could not apply customization for %s", key
                    )
        self._sync_option_widgets()

    def close_control_options(self):
        for control in self.controls.values():
            panel = control.get("options_window")
            if panel is not None and panel.get_visible():
                panel.hide()
                self._update_gear_state(control)

    def _on_options_clicked(self, button, key: str):
        control = self.controls.get(key)
        if control is None:
            return
        self._close_matrix_menus()
        self._close_clock_menus()
        self._close_widget_custom_panels()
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
            anchor = self._control_gear_anchor(control, button)
            self._set_menu_anchor(panel, control["monitor"], anchor)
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
        for record in list(self.records.values()):
            card = record.get("matrix")
            if card is not None and card.should_animate():
                try:
                    card.tick(elapsed)
                except Exception:
                    LOGGER.exception("Matrix animation update failed")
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
        stylesheet += "\n" + build_widget_custom_css(
            colors, self.opacity, self.config
        )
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
            network = record.get("network")
            if network is not None:
                network.chart.queue_draw()
            matrix = record.get("matrix")
            if matrix is not None:
                matrix.canvas.queue_draw()
            clock = record.get("clock")
            if clock is not None:
                clock.canvas.queue_draw()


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
