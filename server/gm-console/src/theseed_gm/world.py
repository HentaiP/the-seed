"""The world pack as the console needs it: zone names, and what the clock says in each zone.

The SDK derives the time of day and the weather from the pack, the world's seed and its minute, exactly as the server
does (`theseed.world.World`). The pack is loaded in the background and again when the save names other files than the
ones that were loaded, so a pack that is large or broken never holds a page.
"""

from __future__ import annotations

import threading
import time

from theseed.core.text import display_text, safe_line

from .store import whole

RETRY_SECONDS = 60.0                        # after a pack that does not match, twice as long after each one more
RETRY_MOST = 3600.0
NOTES_KEPT = 20
NOTE_CHARS = 600


def time_of_day(phases, minute: int) -> str | None:
    """HH:MM of a world minute, where that can be said: in a day of 24 hours that has an `afternoon`, which begins at
    noon (the engine's own light says so: `theseed.session.daytime`). Any other cycle has its phase and no hour."""
    if sum(p.minutes for p in phases) != 1440:
        return None
    before = 0
    for phase in phases:
        if phase.id == "afternoon":
            now = (minute - before + 720) % 1440
            return f"{now // 60:02d}:{now % 60:02d}"
        before += phase.minutes
    return None


class Pack:
    def __init__(self, path, log=None):
        self.path = path
        self.log = log or (lambda line: None)
        self.lock = threading.Lock()
        self.zones: dict = {}
        self.notes: list[str] = []                # what its checks warn of (`zones_of_pack`), and how many there were
        self.noted = 0
        self.files: dict | None = None
        self.state = "off" if path is None else "loading"
        self.tried, self.wait, self.wanted = 0.0, RETRY_SECONDS, None
        self.thread: threading.Thread | None = None
        if path is not None:
            self._start()

    def _start(self) -> None:
        self.tried = time.monotonic()
        self.thread = threading.Thread(target=self._load, name="gm-pack", daemon=True)
        self.thread.start()

    def _load(self) -> None:
        from theseed.world import zones_of_pack
        try:
            notes: list[str] = []
            zones, lock = zones_of_pack(self.path, notes)
        except (Exception, SystemExit) as failure:   # noqa: BLE001 - whatever the pack provokes, the page says "not read"
            self.log(f"the world pack cannot be read: {type(failure).__name__}")
            with self.lock:
                self.state = "unreadable"
            return
        with self.lock:
            self.zones, self.files, self.state = zones, lock["files"], "ok"
            self.notes, self.noted = [display_text(note).replace("\n", " ")[:NOTE_CHARS] for note in notes[:NOTES_KEPT]], len(notes)

    def warnings(self) -> dict:
        """What the checks of the pack loaded warn of: the server serves it all the same, and says it once, in its log at
        its start. A name that gives away an NPC who is not there yet is one (`seed audit --strict` fails for it)."""
        with self.lock:
            return {"count": self.noted, "shown": list(self.notes)}

    def matches(self, files) -> str:
        """`ok` when the pack loaded is the one the save was made with, `other` when it is not (loaded again: after a
        minute, then after longer and longer, up to an hour, and from a minute again when the save names other files), or why there is
        none."""
        with self.lock:
            busy = self.thread is not None and self.thread.is_alive()
            same = self.state == "ok" and self.files == files
            if files != self.wanted:
                self.wanted, self.wait = files, RETRY_SECONDS
            if self.path is not None and not same and not busy and time.monotonic() - self.tried >= self.wait:
                self.wait = min(self.wait * 2, RETRY_MOST)
                self._start()
            return "other" if self.state == "ok" and not same else self.state

    def name(self, zid: str) -> str:
        with self.lock:
            zone = self.zones.get(zid)
        return safe_line(zone.name)[:120] if zone is not None else safe_line(zid)[:120]

    def event(self, zid: str, event: dict, minute: int) -> dict | None:
        """What the pack says of the event the world is at: its title, how many minutes of the world its stage has left at the most, how far
        its counts are, and to which stage a stop leads (None: it is over at once). None when this pack has no such event or stage."""
        with self.lock:
            zone = self.zones.get(zid)
        held = next((one for one in zone.events if one.id == event["id"]), None) if zone is not None else None
        here = next((i for i, stage in enumerate(held.stages) if stage.id == event["stage"]), None) if held is not None else None
        if here is None:
            return None
        stage, counts = held.stages[here], event.get("counts")
        after = None if stage.closing else next((one.id for one in held.stages[here + 1:] if one.closing), None)
        return {"title": safe_line(held.title)[:120], "left": max(0, event["since"] + stage.minutes - minute), "stops_to": after,
                "counts": [{"name": safe_line(count.name)[:60], "have": whole(counts.get(count.id)) if isinstance(counts, dict) else None, "goal": count.goal}
                           for count in held.counts]}

    def clock(self, zid: str, seed: int, minute: int, living: dict | None = None, play=None) -> dict | None:
        """The day, the time of day and the weather in a zone, by the clock, by what the world keeps of it (`living`) and at the pace of
        the server's settings (`play`; None: they are not known, and it is the default one); None without the pack."""
        from theseed.world import WeatherPace, World
        from theseed.world.living import check_living
        with self.lock:
            zone = self.zones.get(zid)
        if zone is None:
            return None
        try:
            here = World(zone, seed=seed, start_minute=minute,
                         weather_pace=WeatherPace(play.weather_minutes, play.weather_stay_percent) if play else WeatherPace())
            if living:
                check_living(here, living, of=("zone",))
            here.hold_living(living or {})        # (the world has it where it stands: nothing is worked out anew)
            phase, _, day = here.phase()
            weather = here.weather()
            clock = time_of_day(here.phases, minute)
        except Exception:                         # noqa: BLE001 - a zone the SDK cannot place in time has no clock
            return None
        return {"day": day, "time": clock, "period": safe_line(phase.name)[:60],
                "weather": safe_line(weather)[:60] if weather else None}
