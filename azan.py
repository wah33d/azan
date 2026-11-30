"""Azan app: a small window that plays the azan (and sunrise audio) at the times in a CSV file.

Usage:
    python azan.py                  # open the app window (keep it open)
    python azan.py --cli            # run without a window, in the terminal
    python azan.py --list           # show today's times (with offsets applied) and exit
    python azan.py --test fajr      # play one item right now and exit
                                    # (fajr, sunrise, dhuhr, asr, maghrib, isha, asmaul_husna)

In the window, every item has an on/off switch, a time offset in minutes (negative = earlier)
and a volume. Press Save to apply the settings and store them in config.json.

Audio files (in the audio/ folder):
    azan_fajar.mp3   Fajr (falls back to azan.mp3 if missing)
    azan.mp3         Dhuhr, Asr, Maghrib, Isha
    nature.mp3       Sunrise
    names.mp3        Asma ul Husna (99 names of Allah), timed from sunrise
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from datetime import time as dtime
from pathlib import Path

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

BASE_DIR = Path(__file__).resolve().parent
TIMES_FILE = BASE_DIR / "data" / "azan_times.csv"
CONFIG_FILE = BASE_DIR / "config.json"
AUDIO_DIR = BASE_DIR / "audio"

ALL_COLUMNS = ["fajr", "sunrise", "dhuhr", "asr", "maghrib", "isha"]

# If the app is started/woken later than this after an event's time, that event is skipped.
GRACE = timedelta(seconds=60)
OFFSET_RANGE = (-180, 180)


@dataclass(frozen=True)
class Item:
    key: str
    label: str
    base: str              # CSV column the time comes from
    audio: tuple[str, ...]  # candidate files in audio/, first existing one is used

    def audio_path(self) -> Path | None:
        for name in self.audio:
            path = AUDIO_DIR / name
            if path.exists():
                return path
        return None


ITEMS = [
    Item("fajr", "Fajr", "fajr", ("azan_fajar.mp3", "azan.mp3")),
    Item("sunrise", "Sunrise", "sunrise", ("nature.mp3",)),
    Item("asmaul_husna", "Asma ul Husna", "sunrise", ("names.mp3",)),
    Item("dhuhr", "Dhuhr", "dhuhr", ("azan.mp3",)),
    Item("asr", "Asr", "asr", ("azan.mp3",)),
    Item("maghrib", "Maghrib", "maghrib", ("azan.mp3",)),
    Item("isha", "Isha", "isha", ("azan.mp3",)),
]
ITEM_BY_KEY = {it.key: it for it in ITEMS}


def item_label(item: Item, day: date) -> str:
    return "Jumu'ah" if item.key == "dhuhr" and day.weekday() == 4 else item.label


def period_label(column: str, day: date) -> str:
    if column == "dhuhr" and day.weekday() == 4:
        return "Jumu'ah"
    return column.capitalize()


# --------------------------------------------------------------------------- data
def load_times(path: Path = TIMES_FILE) -> dict[date, dict[str, dtime]]:
    """Load the CSV into {date: {column: time}}."""
    if not path.exists():
        sys.exit(f"Times file not found: {path}")
    times: dict[date, dict[str, dtime]] = {}
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            d = date.fromisoformat(row["date"])
            times[d] = {c: datetime.strptime(row[c], "%H:%M").time() for c in ALL_COLUMNS}
    return times


def default_settings() -> dict[str, dict]:
    return {it.key: {"enabled": True, "offset_minutes": 0, "volume": 80} for it in ITEMS}


def load_settings() -> dict[str, dict]:
    """Per-item settings from config.json (also understands the old offsets_minutes format)."""
    settings = default_settings()
    if not CONFIG_FILE.exists():
        return settings
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"[!] Could not read {CONFIG_FILE.name}: {exc} (using defaults)")
        return settings

    for key, minutes in data.get("offsets_minutes", {}).items():  # old format
        if key in settings:
            settings[key]["offset_minutes"] = int(minutes)
    for key, values in data.get("items", {}).items():
        if key not in settings or not isinstance(values, dict):
            continue
        s = settings[key]
        s["enabled"] = bool(values.get("enabled", s["enabled"]))
        try:
            s["offset_minutes"] = int(values.get("offset_minutes", s["offset_minutes"]))
            s["volume"] = max(0, min(100, int(values.get("volume", s["volume"]))))
        except (TypeError, ValueError):
            pass
    return settings


def save_settings(settings: dict[str, dict]) -> None:
    data = {"items": {it.key: settings[it.key] for it in ITEMS}}
    CONFIG_FILE.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def event_time(day: date, row: dict[str, dtime], item: Item, offset: int) -> datetime:
    """Original time from the CSV moved by the item's offset."""
    return datetime.combine(day, row[item.base]) + timedelta(minutes=offset)


# --------------------------------------------------------------------------- audio
class Player:
    """Plays several sounds at once (one pygame channel each), loading files in the background."""

    def __init__(self) -> None:
        self.error: str | None = None
        self._lock = threading.Lock()
        self._active: dict[str, object] = {}   # key -> pygame Sound
        self._pending: set[str] = set()        # keys still loading
        self._volumes: dict[str, float] = {}
        try:
            import pygame
            pygame.mixer.init()
            pygame.mixer.set_num_channels(16)
            self._pg = pygame
        except Exception as exc:  # pygame missing or no audio device
            self._pg = None
            self.error = f"Audio unavailable: {exc}"

    def play(self, key: str, path: Path, volume: int) -> None:
        if self._pg is None:
            return
        self.stop(key)
        with self._lock:
            self._pending.add(key)
            self._volumes[key] = volume / 100
        threading.Thread(target=self._load_and_play, args=(key, path), daemon=True).start()

    def _load_and_play(self, key: str, path: Path) -> None:
        try:
            sound = self._pg.mixer.Sound(str(path))
        except Exception as exc:
            with self._lock:
                self._pending.discard(key)
            self.error = f"Could not play {path.name}: {exc}"
            return
        with self._lock:
            if key not in self._pending:  # stopped while loading
                return
            self._pending.discard(key)
            sound.set_volume(self._volumes.get(key, 1.0))
            if sound.play() is not None:
                self._active[key] = sound

    def stop(self, key: str) -> None:
        with self._lock:
            self._pending.discard(key)
            sound = self._active.pop(key, None)
        if sound is not None:
            sound.stop()

    def stop_all(self) -> None:
        for key in self.playing():
            self.stop(key)

    def set_volume(self, key: str, volume: int) -> None:
        with self._lock:
            self._volumes[key] = volume / 100
            sound = self._active.get(key)
        if sound is not None:
            sound.set_volume(volume / 100)

    def playing(self) -> list[str]:
        with self._lock:
            for key in [k for k, s in self._active.items() if s.get_num_channels() == 0]:
                del self._active[key]
            return list(self._pending) + list(self._active)


# --------------------------------------------------------------------------- scheduling
class Scheduler:
    def __init__(self, times: dict[date, dict[str, dtime]]) -> None:
        self.times = times
        self.fired: set[tuple[date, str]] = set()

    def due(self, now: datetime, settings: dict[str, dict]) -> list[Item]:
        """Items whose time has just arrived. Each item fires at most once per day."""
        out = []
        for day in (now.date() - timedelta(days=1), now.date()):  # yesterday: offsets past midnight
            row = self.times.get(day)
            if not row:
                continue
            for item in ITEMS:
                s = settings[item.key]
                key = (day, item.key)
                if not s["enabled"] or key in self.fired:
                    continue
                when = event_time(day, row, item, s["offset_minutes"])
                if when <= now < when + GRACE:
                    self.fired.add(key)
                    out.append(item)
                elif now >= when + GRACE:
                    self.fired.add(key)  # too late (app started after it); don't play
        self.fired = {k for k in self.fired if k[0] >= now.date() - timedelta(days=1)}
        return out

    def upcoming(self, now: datetime, settings: dict[str, dict]) -> tuple[Item, datetime] | None:
        """Next enabled item still to come (today or tomorrow)."""
        best = None
        for day in (now.date() - timedelta(days=1), now.date(), now.date() + timedelta(days=1)):
            row = self.times.get(day)
            if not row:
                continue
            for item in ITEMS:
                s = settings[item.key]
                if not s["enabled"]:
                    continue
                when = event_time(day, row, item, s["offset_minutes"])
                if when > now and (best is None or when < best[1]):
                    best = (item, when)
        return best

    def previous(self, now: datetime, settings: dict[str, dict]) -> datetime | None:
        """Time of the last enabled item that has already happened (for the progress bar)."""
        best = None
        for day in (now.date() - timedelta(days=1), now.date()):
            row = self.times.get(day)
            if not row:
                continue
            for item in ITEMS:
                s = settings[item.key]
                if not s["enabled"]:
                    continue
                when = event_time(day, row, item, s["offset_minutes"])
                if when <= now and (best is None or when > best):
                    best = when
        return best

    def current_period(self, now: datetime) -> tuple[str, datetime] | None:
        """Which prayer time we are in now (by the original CSV times)."""
        best = None
        for day in (now.date() - timedelta(days=1), now.date()):
            row = self.times.get(day)
            if not row:
                continue
            for col in ALL_COLUMNS:
                when = datetime.combine(day, row[col])
                if when <= now and (best is None or when > best[1]):
                    best = (period_label(col, day), when)
        return best


def fmt_left(delta: timedelta) -> str:
    total = max(0, int(delta.total_seconds()))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}"


# --------------------------------------------------------------------------- GUI
THEMES = {
    "dark": {
        "bg": "#0e1116", "card": "#161a21", "field": "#212731", "field_hover": "#2a313d",
        "line": "#20252e", "text": "#e9ebee", "muted": "#8b94a1", "faint": "#565e6b",
        "accent": "#2bc48f", "accent_hover": "#3dd6a0", "accent_soft": "#183a2f",
        "on_accent": "#05140e", "track": "#2a313b", "knob": "#ffffff",
        "hero": "#10291f", "hero_track": "#1c4334", "hero_muted": "#8fb5a5",
    },
    "light": {
        "bg": "#f2f4f6", "card": "#ffffff", "field": "#eef1f4", "field_hover": "#e2e7ec",
        "line": "#edf0f3", "text": "#15181c", "muted": "#68717d", "faint": "#a7aeb8",
        "accent": "#0e8a5f", "accent_hover": "#0b7a53", "accent_soft": "#e0f2ea",
        "on_accent": "#ffffff", "track": "#dce1e6", "knob": "#ffffff",
        "hero": "#e4f3ec", "hero_track": "#c7e4d7", "hero_muted": "#4f7465",
    },
}


def system_uses_light_theme() -> bool:
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
        return bool(winreg.QueryValueEx(key, "AppsUseLightTheme")[0])
    except Exception:
        return False


def blend(c1: str, c2: str, t: float) -> str:
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(a, b))


def run_gui(times, settings) -> None:
    import tkinter as tk
    import tkinter.font as tkfont

    try:  # crisp text on high-DPI Windows screens
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    dark = not system_uses_light_theme()
    C = THEMES["dark" if dark else "light"]

    root = tk.Tk()
    root.withdraw()  # build first, then show (no flicker)
    root.title("Azan")
    root.configure(bg=C["bg"])
    root.resizable(False, False)
    scale = root.winfo_fpixels("1i") / 96

    def px(v: float) -> int:
        return int(round(v * scale))

    families = set(tkfont.families(root))

    def pick(*names: str) -> str:
        return next((n for n in names if n in families), "TkDefaultFont")

    F_TEXT = pick("Segoe UI Variable Text", "Segoe UI")
    F_SEMI = pick("Segoe UI Variable Text Semibold", "Segoe UI Semibold", "Segoe UI")
    F_DISP = pick("Segoe UI Variable Display Semib", "Segoe UI Semibold", "Segoe UI")
    F_LIGHT = pick("Segoe UI Variable Display Light", "Segoe UI Light", "Segoe UI")

    def label(parent, text="", font=(F_TEXT, 10), fg=None, bg=None, **kw) -> tk.Label:
        kw.setdefault("padx", 0)
        kw.setdefault("pady", 0)
        return tk.Label(parent, text=text, font=font, fg=fg or C["text"],
                        bg=bg or parent["bg"], bd=0, **kw)

    def round_rect(cv: tk.Canvas, x1, y1, x2, y2, r, **kw):
        r = min(r, (x2 - x1) / 2, (y2 - y1) / 2)
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
               x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        return cv.create_polygon(pts, smooth=True, **kw)

    # ---------------------------------------------------------------- widgets
    class Card(tk.Canvas):
        """Rounded panel; put children in .body."""

        def __init__(self, master, fill: str, pad=(20, 18), radius=16):
            super().__init__(master, bg=master["bg"], highlightthickness=0, bd=0)
            self.fill, self.radius = fill, px(radius)
            self.padx, self.pady = px(pad[0]), px(pad[1])
            self.body = tk.Frame(self, bg=fill)
            self.win = self.create_window(self.padx, self.pady, window=self.body, anchor="nw")
            self.inner_w: int | None = None
            self.size = (0, 0)
            self.body.bind("<Configure>", lambda e: self.layout())

        def set_width(self, w: int) -> None:
            self.inner_w = w
            self.itemconfigure(self.win, width=w)
            self.layout()

        def layout(self) -> None:
            w = (self.inner_w or self.body.winfo_reqwidth()) + 2 * self.padx
            h = self.body.winfo_reqheight() + 2 * self.pady
            if (w, h) == self.size:
                return
            self.size = (w, h)
            self.configure(width=w, height=h)
            self.delete("bg")
            round_rect(self, 0, 0, w, h, self.radius, fill=self.fill, outline="", tags="bg")
            self.tag_lower("bg")

    class Switch(tk.Canvas):
        """Animated on/off toggle bound to a BooleanVar."""

        W, H = 40, 22

        def __init__(self, master, variable: tk.BooleanVar):
            super().__init__(master, width=px(self.W), height=px(self.H), bg=master["bg"],
                             highlightthickness=0, cursor="hand2")
            self.var = variable
            self.pos = 1.0 if variable.get() else 0.0
            self.job = None
            self.bind("<Button-1>", lambda e: self.var.set(not self.var.get()))
            variable.trace_add("write", lambda *a: self.animate())
            self.draw()

        def animate(self) -> None:
            if self.job:
                self.after_cancel(self.job)
            target = 1.0 if self.var.get() else 0.0

            def step():
                d = target - self.pos
                if abs(d) < 0.02:
                    self.pos, self.job = target, None
                    self.draw()
                    return
                self.pos += d * 0.4
                self.draw()
                self.job = self.after(15, step)

            step()

        def draw(self) -> None:
            self.delete("all")
            w, h = px(self.W), px(self.H)
            c = blend(C["track"], C["accent"], self.pos)
            r = h / 2
            self.create_oval(0, 0, h - 1, h - 1, fill=c, outline=c)
            self.create_oval(w - h, 0, w - 1, h - 1, fill=c, outline=c)
            self.create_rectangle(r, 0, w - r, h - 1, fill=c, outline=c)
            k = r - px(3)
            x = r + (w - 2 * r) * self.pos
            self.create_oval(x - k, r - k, x + k, r + k, fill=C["knob"], outline=C["knob"])

    class Slider(tk.Canvas):
        """Flat 0-100 slider bound to a DoubleVar (click, drag or mouse wheel)."""

        def __init__(self, master, variable: tk.DoubleVar, length=120):
            self.L, self.H = px(length), px(22)
            super().__init__(master, width=self.L, height=self.H, bg=master["bg"],
                             highlightthickness=0, cursor="hand2")
            self.var, self.dim, self.hover = variable, False, False
            self.r = px(7)
            for ev in ("<Button-1>", "<B1-Motion>"):
                self.bind(ev, self.on_drag)
            self.bind("<MouseWheel>", self.on_wheel)
            self.bind("<Enter>", lambda e: self.set_hover(True))
            self.bind("<Leave>", lambda e: self.set_hover(False))
            variable.trace_add("write", lambda *a: self.draw())
            self.draw()

        def on_drag(self, e) -> None:
            span = self.L - 2 * self.r
            self.var.set(round(max(0, min(100, (e.x - self.r) / span * 100))))

        def on_wheel(self, e) -> None:
            self.var.set(max(0, min(100, round(self.var.get()) + (5 if e.delta > 0 else -5))))

        def set_hover(self, on: bool) -> None:
            self.hover = on
            self.draw()

        def set_dim(self, dim: bool) -> None:
            if dim != self.dim:
                self.dim = dim
                self.draw()

        def draw(self) -> None:
            self.delete("all")
            cy, r = self.H / 2, self.r
            x = r + (self.L - 2 * r) * self.var.get() / 100
            fill = C["faint"] if self.dim else C["accent"]
            t = px(4)
            self.create_line(r, cy, self.L - r, cy, width=t, fill=C["track"], capstyle="round")
            self.create_line(r, cy, x, cy, width=t, fill=fill, capstyle="round")
            k = r if self.hover else r - px(1)
            self.create_oval(x - k, cy - k, x + k, cy + k, fill=C["knob"], outline=fill,
                             width=px(2))

    class Stepper(tk.Canvas):
        """Rounded − value + control for the offset (also mouse wheel)."""

        def __init__(self, master, variable: tk.StringVar):
            self.W, self.H = px(104), px(30)
            super().__init__(master, width=self.W, height=self.H, bg=master["bg"],
                             highlightthickness=0)
            self.var = variable
            self.hot: str | None = None
            self.entry = tk.Entry(self, textvariable=variable, width=4, justify="center",
                                  font=(F_SEMI, 10), relief="flat", bd=0, bg=C["field"],
                                  fg=C["text"], insertbackground=C["text"],
                                  disabledbackground=C["field"], highlightthickness=0)
            self.create_window(self.W / 2, self.H / 2, window=self.entry)
            self.bind("<Button-1>", self.on_click)
            self.bind("<Motion>", self.on_motion)
            self.bind("<Leave>", lambda e: self.set_hot(None))
            for w in (self, self.entry):
                w.bind("<MouseWheel>", lambda e: self.step(1 if e.delta > 0 else -1))
            self.draw()

        def zone(self, x: int) -> str | None:
            if x < self.H:
                return "minus"
            if x > self.W - self.H:
                return "plus"
            return None

        def on_motion(self, e) -> None:
            self.set_hot(self.zone(e.x))

        def set_hot(self, z: str | None) -> None:
            if z != self.hot:
                self.hot = z
                self.configure(cursor="hand2" if z else "")
                self.draw()

        def on_click(self, e) -> None:
            z = self.zone(e.x)
            if z:
                self.step(1 if z == "plus" else -1)

        def step(self, d: int) -> None:
            try:
                v = int(self.var.get())
            except ValueError:
                v = 0
            self.var.set(str(max(OFFSET_RANGE[0], min(OFFSET_RANGE[1], v + d))))

        def draw(self) -> None:
            self.delete("bg")
            W, H = self.W, self.H
            round_rect(self, 0, 0, W, H, H / 2, fill=C["field"], outline="", tags="bg")
            for z, cx, sym in (("minus", H / 2, "−"), ("plus", W - H / 2, "+")):
                if self.hot == z:
                    k = H / 2 - px(3)
                    self.create_oval(cx - k, H / 2 - k, cx + k, H / 2 + k,
                                     fill=C["field_hover"], outline="", tags="bg")
                self.create_text(cx, H / 2 - px(1), text=sym, font=(F_SEMI, 12),
                                 fill=C["text"] if self.hot == z else C["muted"], tags="bg")
            self.tag_lower("bg")

    class PlayButton(tk.Canvas):
        """Round ▶ / ■ button."""

        def __init__(self, master, command):
            self.D = px(32)
            super().__init__(master, width=self.D, height=self.D, bg=master["bg"],
                             highlightthickness=0, cursor="hand2")
            self.playing, self.hover = False, False
            self.bind("<Button-1>", lambda e: command())
            self.bind("<Enter>", lambda e: self.set(hover=True))
            self.bind("<Leave>", lambda e: self.set(hover=False))
            self.draw()

        def set(self, playing=None, hover=None) -> None:
            new = (self.playing if playing is None else playing,
                   self.hover if hover is None else hover)
            if new != (self.playing, self.hover):
                self.playing, self.hover = new
                self.draw()

        def draw(self) -> None:
            self.delete("all")
            D = self.D
            if self.playing:
                bg, fg = (C["accent_hover"] if self.hover else C["accent"]), C["on_accent"]
            else:
                bg, fg = (C["accent_soft"] if self.hover else C["field"]), \
                         (C["accent"] if self.hover else C["text"])
            self.create_oval(0, 0, D - 1, D - 1, fill=bg, outline=bg)
            c, s = D / 2, D * 0.16
            if self.playing:
                self.create_rectangle(c - s, c - s, c + s, c + s, fill=fg, outline=fg)
            else:
                self.create_polygon(c - s * 0.8, c - s * 1.15, c - s * 0.8, c + s * 1.15,
                                    c + s * 1.3, c, fill=fg, outline=fg)

    class Pill(tk.Canvas):
        """Rounded button or chip. kind: primary | ghost | chip."""

        def __init__(self, master, text: str, kind="ghost", command=None, min_w=0,
                     font=(F_SEMI, 10), dot: str | None = None, height: int | None = None):
            self.kind, self.command, self.min_w, self.font = kind, command, px(min_w), font
            self.dot, self.text = dot, text
            self.enabled, self.hover = True, False
            self.H = px(height or (28 if kind == "chip" else 34))
            super().__init__(master, height=self.H, bg=master["bg"], highlightthickness=0)
            if command:
                self.bind("<Button-1>", lambda e: self.enabled and self.command())
                self.bind("<Enter>", lambda e: self.set_hover(True))
                self.bind("<Leave>", lambda e: self.set_hover(False))
            self.draw()

        def set_text(self, text: str) -> None:
            if text != self.text:
                self.text = text
                self.draw()

        def set_enabled(self, on: bool) -> None:
            if on != self.enabled:
                self.enabled = on
                self.draw()

        def set_hover(self, on: bool) -> None:
            self.hover = on
            self.draw()

        def draw(self) -> None:
            self.delete("all")
            f = tkfont.Font(root=root, font=self.font)
            pad = px(18) if self.kind != "chip" else px(12)
            dot_w = px(14) if self.dot else 0
            w = max(self.min_w, f.measure(self.text) + 2 * pad + dot_w)
            H = self.H
            self.configure(width=w, cursor="hand2" if self.command and self.enabled else "")
            if self.kind == "primary" and self.enabled:
                bg = C["accent_hover"] if self.hover else C["accent"]
                fg = C["on_accent"]
            elif self.kind == "chip":
                bg, fg = C["field"], C["text"]
            else:
                bg = C["field_hover"] if self.hover and self.enabled else C["field"]
                fg = C["text"] if self.enabled else C["faint"]
            round_rect(self, 0, 0, w, H, H / 2, fill=bg, outline=bg)
            x = (w + dot_w) / 2
            if self.dot:
                r = px(3.5)
                dx = pad + r
                self.create_oval(dx - r, H / 2 - r, dx + r, H / 2 + r, fill=self.dot, outline="")
            self.create_text(x, H / 2, text=self.text, font=self.font, fill=fg)

    class Progress(tk.Canvas):
        def __init__(self, master, track: str):
            self.H = px(6)
            super().__init__(master, height=self.H, width=1, bg=master["bg"],
                             highlightthickness=0)
            self.track, self.value = track, 0.0
            self.bind("<Configure>", lambda e: self.draw())

        def set(self, v: float) -> None:
            v = max(0.0, min(1.0, v))
            if abs(v - self.value) > 0.0005:
                self.value = v
                self.draw()

        def draw(self) -> None:
            self.delete("all")
            w, h = self.winfo_width(), self.H
            round_rect(self, 0, 0, w, h, h / 2, fill=self.track, outline="")
            fw = max(h, w * self.value)
            if self.value > 0:
                round_rect(self, 0, 0, fw, h, h / 2, fill=C["accent"], outline="")

    # ---------------------------------------------------------------- layout
    outer = tk.Frame(root, bg=C["bg"], padx=px(18), pady=px(16))
    outer.pack(fill="both", expand=True)

    # header: clock + date, current period chip
    header = tk.Frame(outer, bg=C["bg"])
    header.pack(fill="x", pady=(0, px(12)))
    header.columnconfigure(0, weight=1)
    clock_lbl = label(header, font=(F_LIGHT, 30))
    clock_lbl.grid(row=0, column=0, sticky="w")
    date_lbl = label(header, font=(F_TEXT, 10), fg=C["muted"])
    date_lbl.grid(row=1, column=0, sticky="w")
    current_chip = Pill(header, "—", kind="chip", font=(F_TEXT, 9), dot=C["accent"])
    current_chip.grid(row=0, column=1, rowspan=2, sticky="e")

    # hero: next event, countdown, progress, now playing
    hero = Card(outer, fill=C["hero"], pad=(22, 20), radius=18)
    hero.pack(fill="x")
    hb = hero.body
    hb.columnconfigure(0, weight=1)
    label(hb, "NEXT", font=(F_SEMI, 8), fg=C["hero_muted"]).grid(row=0, column=0, sticky="w")
    label(hb, "TIME LEFT", font=(F_SEMI, 8), fg=C["hero_muted"]).grid(row=0, column=1, sticky="e")
    next_name = label(hb, font=(F_DISP, 22))
    next_name.grid(row=1, column=0, sticky="w")
    left_lbl = label(hb, font=(F_DISP, 26), fg=C["accent"])
    left_lbl.grid(row=1, column=1, rowspan=2, sticky="e")
    next_when = label(hb, font=(F_TEXT, 10), fg=C["hero_muted"])
    next_when.grid(row=2, column=0, sticky="w")
    progress = Progress(hb, C["hero_track"])
    progress.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(px(16), px(14)))
    play_row = tk.Frame(hb, bg=C["hero"])
    play_row.grid(row=4, column=0, columnspan=2, sticky="ew")
    playing_lbl = label(play_row, font=(F_TEXT, 10), fg=C["hero_muted"])
    playing_lbl.pack(side="left")
    player = Player()
    stop_btn = Pill(play_row, "Stop all", kind="ghost", command=player.stop_all,
                    font=(F_SEMI, 9), height=28)
    stop_btn.pack(side="right")

    # list of items
    card = Card(outer, fill=C["card"], pad=(20, 12), radius=18)
    card.pack(fill="x", pady=(px(12), 0))
    cb = card.body
    cb.columnconfigure(1, weight=1)
    for col, text in ((1, "PRAYER"), (2, "TIME"), (3, "OFFSET · MIN"), (4, "VOLUME")):
        label(cb, text, font=(F_SEMI, 8), fg=C["faint"]).grid(
            row=0, column=col, columnspan=2 if col == 4 else 1, sticky="w",
            padx=px(8), pady=(px(6), px(6)))

    rows: dict[str, dict] = {}
    scheduler = Scheduler(times)

    def ui_values(key: str) -> dict | None:
        r = rows[key]
        try:
            offset = int(r["offset"].get())
        except ValueError:
            return None
        return {"enabled": r["enabled"].get(), "offset_minutes": offset,
                "volume": int(round(r["volume"].get()))}

    for i, item in enumerate(ITEMS):
        s = settings[item.key]
        enabled = tk.BooleanVar(value=s["enabled"])
        offset = tk.StringVar(value=str(s["offset_minutes"]))
        volume = tk.DoubleVar(value=s["volume"])
        r = 2 * i + 2

        tk.Frame(cb, bg=C["line"], height=1).grid(row=r - 1, column=0, columnspan=7, sticky="ew")
        Switch(cb, enabled).grid(row=r, column=0, padx=(0, px(8)), pady=px(9))
        name_box = tk.Frame(cb, bg=C["card"])
        name_box.grid(row=r, column=1, sticky="w", padx=px(8))
        name = label(name_box, item.label, font=(F_SEMI, 11), width=13, anchor="w")
        name.pack(side="left")
        badge = label(name_box, font=(F_SEMI, 7), fg=C["accent"], width=6, pady=px(2))
        badge.pack(side="left", padx=(px(2), 0))
        time_lbl = label(cb, font=(F_DISP, 13), width=5, anchor="w")
        time_lbl.grid(row=r, column=2, sticky="w", padx=px(8))
        Stepper(cb, offset).grid(row=r, column=3, sticky="w", padx=px(8))
        slider = Slider(cb, volume)
        slider.grid(row=r, column=4, padx=(px(8), px(4)))
        vol_lbl = label(cb, font=(F_TEXT, 9), fg=C["muted"], width=4, anchor="w")
        vol_lbl.grid(row=r, column=5, sticky="w")
        test_btn = PlayButton(cb, command=lambda it=item: test_play(it))
        test_btn.grid(row=r, column=6, padx=(px(6), 0))

        rows[item.key] = {"enabled": enabled, "offset": offset, "volume": volume, "name": name,
                          "badge": badge, "time": time_lbl, "slider": slider, "test": test_btn,
                          "state": None}

        def on_volume(*_, key=item.key, var=volume, lbl=vol_lbl):
            v = int(round(var.get()))
            lbl.configure(text=f"{v}%")
            player.set_volume(key, v)

        volume.trace_add("write", on_volume)
        on_volume()

    # bottom bar
    bottom = tk.Frame(outer, bg=C["bg"])
    bottom.pack(fill="x", pady=(px(14), 0))
    msg_lbl = label(bottom, font=(F_TEXT, 9), fg=C["muted"])
    msg_lbl.pack(side="left")
    save_btn = Pill(bottom, "Save changes", kind="primary", command=lambda: save(), min_w=130)
    save_btn.pack(side="right")

    # every card gets the same width
    root.update_idletasks()
    inner = max(hero.body.winfo_reqwidth() + 2 * hero.padx,
                card.body.winfo_reqwidth() + 2 * card.padx)
    hero.set_width(inner - 2 * hero.padx)
    card.set_width(inner - 2 * card.padx)

    # ---------------------------------------------------------------- behaviour
    message = {"text": "", "until": datetime.min}

    def flash(text: str, seconds: int = 4) -> None:
        message["text"], message["until"] = text, datetime.now() + timedelta(seconds=seconds)

    def start(item: Item, volume: int) -> None:
        path = item.audio_path()
        if path is None:
            flash(f"Missing audio for {item.label}: {item.audio[0]}", 8)
            return
        player.play(item.key, path, volume)

    def test_play(item: Item) -> None:
        if item.key in player.playing():
            player.stop(item.key)
        else:
            start(item, int(round(rows[item.key]["volume"].get())))

    def save() -> None:
        new = {}
        for item in ITEMS:
            v = ui_values(item.key)
            if v is None or not OFFSET_RANGE[0] <= v["offset_minutes"] <= OFFSET_RANGE[1]:
                flash(f"{item.label}: offset must be a whole number "
                      f"from {OFFSET_RANGE[0]} to {OFFSET_RANGE[1]}", 6)
                return
            new[item.key] = v
        try:
            save_settings(new)
        except OSError as exc:
            flash(f"Could not save: {exc}", 8)
            return
        settings.update(new)
        flash("Saved ✓")
        root.focus_set()

    def tick() -> None:
        now = datetime.now()
        today = now.date()

        for item in scheduler.due(now, settings):
            start(item, settings[item.key]["volume"])

        clock_lbl.configure(text=f"{now:%H:%M:%S}")
        date_lbl.configure(text=f"{now:%A, %d %B %Y}")

        nxt = scheduler.upcoming(now, settings)
        if nxt:
            nitem, when = nxt
            day = "today" if when.date() == today else "tomorrow"
            next_name.configure(text=item_label(nitem, when.date()))
            next_when.configure(text=f"at {when:%H:%M} · {day}")
            left_lbl.configure(text=fmt_left(when - now))
            prev = scheduler.previous(now, settings)
            if prev:
                total = (when - prev).total_seconds()
                progress.set((now - prev).total_seconds() / total if total > 0 else 0)
        else:
            nitem = None
            next_name.configure(text="Nothing scheduled")
            next_when.configure(text="Turn an item on below")
            left_lbl.configure(text="—")
            progress.set(0)

        cur = scheduler.current_period(now)
        current_chip.set_text(f"{cur[0]} · since {cur[1]:%H:%M}" if cur else "—")

        playing = player.playing()
        if playing:
            playing_lbl.configure(text="♪  Playing " + ", ".join(ITEM_BY_KEY[k].label
                                                               for k in playing),
                                  fg=C["accent"])
        else:
            playing_lbl.configure(text="Nothing playing", fg=C["hero_muted"])
        stop_btn.set_enabled(bool(playing))

        row = times.get(today)
        dirty = False
        for item in ITEMS:
            r = rows[item.key]
            v = ui_values(item.key)
            if v != settings[item.key]:
                dirty = True
            on = r["enabled"].get()
            is_next = nitem is not None and nitem.key == item.key and when.date() == today
            if row and v is not None:
                t = f"{event_time(today, row, item, v['offset_minutes']):%H:%M}"
            else:
                t = "--:--"
            state = (item_label(item, today), on, is_next, t)
            if state != r["state"]:
                r["state"] = state
                r["name"].configure(text=state[0],
                                    fg=C["accent"] if is_next else C["text"] if on else C["faint"])
                r["time"].configure(text=t, fg=C["text"] if on else C["faint"])
                r["badge"].configure(text="NEXT" if is_next else "",
                                     bg=C["accent_soft"] if is_next else C["card"])
                r["slider"].set_dim(not on)
            r["test"].set(playing=item.key in playing)

        if now < message["until"]:
            msg_lbl.configure(text=message["text"])
        elif player.error:
            msg_lbl.configure(text=player.error)
        elif row is None:
            msg_lbl.configure(text=f"No times for {today} in {TIMES_FILE.name}")
        else:
            msg_lbl.configure(text="● Unsaved changes" if dirty else "Settings saved in config.json")
        save_btn.set_enabled(dirty)

        root.after(500, tick)

    def on_close() -> None:
        player.stop_all()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.bind("<Control-s>", lambda e: save())
    root.bind("<Escape>", lambda e: root.focus_set())
    tick()
    root.deiconify()

    try:  # dark title bar on Windows 10/11
        import ctypes
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        val = ctypes.c_int(1 if dark else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        pass

    root.mainloop()


# --------------------------------------------------------------------------- terminal modes
def show_day(times, day: date, settings) -> None:
    row = times.get(day)
    if row is None:
        print(f"No times for {day}")
        return
    print(f"Times for {day:%A %Y-%m-%d}")
    for item in ITEMS:
        s = settings[item.key]
        when = event_time(day, row, item, s["offset_minutes"])
        off = f"{s['offset_minutes']:+d} min" if s["offset_minutes"] else ""
        state = "" if s["enabled"] else "  (off)"
        print(f"  {item_label(item, day):<15}{when:%H:%M}  {off:<9} vol {s['volume']:>3}%{state}")


def run_cli(times, settings) -> None:
    player = Player()
    if player.error:
        print(f"[!] {player.error}")
    scheduler = Scheduler(times)
    last = None
    print("Azan app running. Press Ctrl+C to stop.")
    show_day(times, date.today(), settings)
    while True:
        now = datetime.now()
        for item in scheduler.due(now, settings):
            path = item.audio_path()
            if path is None:
                print(f"[!] Missing audio for {item.label}: {item.audio[0]}")
                continue
            print(f"[{now:%H:%M:%S}] Playing {item.label} ({path.name})", flush=True)
            player.play(item.key, path, settings[item.key]["volume"])
        nxt = scheduler.upcoming(now, settings)
        if nxt and nxt != last:
            print(f"Next: {item_label(nxt[0], nxt[1].date())} at {nxt[1]:%a %Y-%m-%d %H:%M}", flush=True)
            last = nxt
        time.sleep(1)


def main() -> None:
    parser = argparse.ArgumentParser(description="Play azan at prayer times from a CSV file.")
    parser.add_argument("--cli", action="store_true", help="run in the terminal without a window")
    parser.add_argument("--list", action="store_true", help="show today's times and exit")
    parser.add_argument("--test", choices=list(ITEM_BY_KEY), metavar="ITEM",
                        help=f"play one item now and exit ({', '.join(ITEM_BY_KEY)})")
    args = parser.parse_args()

    settings = load_settings()

    if args.test:
        item = ITEM_BY_KEY[args.test]
        path = item.audio_path()
        if path is None:
            sys.exit(f"Missing audio for {item.label}: {item.audio[0]}")
        player = Player()
        if player.error:
            sys.exit(player.error)
        print(f"Playing {item.label} ({path.name}). Ctrl+C to stop.")
        player.play(item.key, path, settings[item.key]["volume"])
        try:
            time.sleep(0.5)
            while player.playing():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        return

    times = load_times()
    if args.list:
        show_day(times, date.today(), settings)
        return

    try:
        if args.cli:
            run_cli(times, settings)
        else:
            run_gui(times, settings)
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
