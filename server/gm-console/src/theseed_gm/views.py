"""What the pages show, worked out of what the store read. No page holds an action, a narration, a conversation with
support, an appearance or an NPC's memory; the one view that holds what a player wrote is `content`.

Every number says where it is from by its place in the answer, and a record that could not be read is counted as such
(`unread`): a page never takes "could not be read" for "none".
"""

from __future__ import annotations

import datetime
import math
import shutil
import statistics
import time
import zoneinfo

from theseed.core.text import display_text, safe_line
from theseed_server.play_admin import event_mark
from theseed_server.settings import PlaySettings, read_config

from . import sources
from .costs import Costs
from .settings import Settings
from .store import MISSING, OK, Read, Store, whole
from .world import Pack

ONLINE = (300, 900)
DAY = 86400
TURNS_LISTED = 20
ANNOUNCEMENTS_LISTED = 50


class Server:
    """What the server's own configuration says that the console shows (`server.config`), read again when it changed.
    `state` is how the last look went: `ok`, `off` (none is configured), `missing`, or `unreadable` (a key this console's
    copy of the server does not know is that too: the server was updated and the console was not)."""

    def __init__(self, path):
        self.path = path
        self.kept: tuple | None = None
        self.state = "off" if path is None else "unreadable"

    def read(self) -> PlaySettings | None:
        if self.path is None:
            return None
        try:
            info = self.path.stat()
            stamp = (info.st_ino, info.st_size, info.st_mtime_ns)
            if self.kept is None or self.kept[0] != stamp:
                self.kept = (stamp, read_config(self.path).get("play") or PlaySettings())
            self.state = OK
            return self.kept[1]
        except (OSError, ValueError, TypeError) as failure:
            self.state = MISSING if isinstance(failure, FileNotFoundError) else "unreadable"
            return None


def hour_began(at: float, timezone: str) -> float:
    """When the clock's hour of a time began, in a time zone (some are off by a half)."""
    zone = datetime.timezone.utc if timezone == "UTC" else zoneinfo.ZoneInfo(timezone)
    second = math.floor(at)                       # (a fraction would leave a hair before the hour)
    here = datetime.datetime.fromtimestamp(second, zone)
    return float(second - here.minute * 60 - here.second)


def day_bounds(now: float, timezone: str) -> tuple[str, float]:
    """(today, the second it began) in a time zone."""
    zone = datetime.timezone.utc if timezone == "UTC" else zoneinfo.ZoneInfo(timezone)
    here = datetime.datetime.fromtimestamp(now, zone)
    return here.strftime("%Y-%m-%d"), here.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


class Views:
    def __init__(self, settings: Settings, store: Store, health: sources.Health, pack: Pack, now=time.time,
                 unconfined=(), log=None):
        self.settings, self.store, self.health, self.pack, self.now = settings, store, health, pack, now
        self.server = Server(settings.server_config)
        self.unconfined = list(unconfined)          # what the service manager's limits do not keep (`confine`)
        self.costs = Costs(store, settings.prices, log)

    # -- shared pieces

    def _today(self, now: float) -> tuple[str, float, PlaySettings | None, bool]:
        """(the day it is, when it began, the server's configuration, whether that day is the server's: without its
        configuration, or with a time zone this host does not know, it is the console's, and may be another)."""
        play = self.server.read()
        if play is not None:
            try:
                return *day_bounds(now, play.rate_limits.daily_reset_timezone), play, True
            except Exception:                     # noqa: BLE001 - the server's zone is not known on this host
                pass
        return *day_bounds(now, self.settings.timezone), play, False

    def _all_turns(self, pids, count=None) -> tuple[dict[str, float], int]:
        """Count one file at a time; retain only the last activity of each player."""
        out, unread = {}, 0
        for pid in pids:
            found = self.store.turns(pid)
            if found.ok:
                if found.value:
                    out[pid] = found.value[-1]["created"]
                if count is not None:
                    for turn in found.value:
                        count(turn)
            elif found.state != MISSING:
                unread += 1
        return out, unread

    @staticmethod
    def _last(pid: str, sessions: dict, turns: dict) -> float | None:
        """When a player last did something: sent a turn (when it was done is the server's doing, hours later perhaps, at a
        start that voids it), or made a request their session was marked by (once a minute)."""
        times = [turns[pid]] if pid in turns else []
        if pid in sessions:
            times.append(sessions[pid][1])
        return max(times) if times else None

    def status(self) -> dict:
        """What the top of every page shows."""
        paused = self.store.state()
        return {"health": self.health.look(), "paused": paused.value["paused"] if paused.ok else None,
                "paused_state": paused.state, "now": self.now()}

    # -- the overview

    def overview(self) -> dict:
        now = self.now()
        today, midnight, _, sure = self._today(now)
        players, sessions, world = self.store.players(), self.store.sessions(), self.store.world()
        names = self.store.names("turns")
        listed = names.ok or names.state == MISSING
        reasons: dict[str, int] = {}
        counts = dict.fromkeys(("total", "committed", "voided", "queued", "running", "unknown"), 0)
        first = hour_began(now, self.settings.timezone) - 23 * 3600
        hours = [{"at": first + i * 3600, "committed": 0, "voided": 0} for i in range(24)]
        took = []

        def count(turn):
            status, created = turn["status"], turn["created"]
            counts["unknown"] += turn["unknown"]
            if created >= midnight:
                counts["total"] += 1
                if status == "voided":
                    reason = safe_line(turn["reason"])[:60]
                    reasons[reason] = reasons.get(reason, 0) + 1
            if status in ("queued", "running"):
                counts[status] += 1
                return
            if created >= midnight:
                counts[status] += 1
            slot = int(((turn["finished"] or created) - first) // 3600)
            if 0 <= slot < 24:
                hours[slot][status] += 1
            if status == "committed" and now - DAY <= created <= now and turn["started"] is not None \
                    and turn["finished"] is not None and turn["finished"] >= turn["started"]:
                took.append(turn["finished"] - turn["started"])

        turns, unread = self._all_turns(names.value if names.ok else [], count)
        online = None
        if sessions.ok:
            last = {pid: self._last(pid, sessions.value, turns) for pid in {*sessions.value, *turns}}
            online = [sum(1 for at in last.values() if at is not None and now - at <= span) for span in ONLINE]
        disk = None
        try:
            usage = shutil.disk_usage(self.settings.data)
            disk = {"total": usage.total, "free": usage.free}
        except OSError:
            pass
        clock = None
        if world.ok:
            start = min(world.value["zones"], default=None)
            self.pack.matches(world.value["pack"])
            clock = self.pack.clock(start, world.value["seed"], world.value["minute"], world.value["living"].get(start), self.server.read()) if start else None
        log = sources.read_log(self.settings.logs)
        return {**self.status(), "today": today, "world": clock, "world_state": world.state,
                "version": sources.read_version(self.settings.version_file), "started": log.get("started"),
                "server_config": self.server.state, "pack_warnings": self.pack.warnings()["count"],
                "players": len(players.value) if players.ok else None, "players_state": players.state,
                "online": online, "sessions_state": sessions.state,
                "turns": {"state": OK if listed else names.state, "unread": unread, "partial": unread > 0 or not listed,
                          **counts, "reasons": reasons,
                          "hours": hours if listed else None, "median": statistics.median(took) if took else None,
                          "slowest": max(took) if took else None},
                "log": {"state": log["state"], "newest": log.get("newest"), "since": log.get("since"),
                        "troubles": log.get("troubles", [])},
                "unconfined": self.unconfined, "usage": self.costs.short(today, now, sure),
                "backup": sources.read_backup(self.settings, now), "disk": disk}

    # -- the players

    def _consent(self, rec: dict, play: PlaySettings | None) -> str:
        """`granted`, `declined` or `unanswered`, to the current notice; `off` when nobody is asked. Without the server's
        configuration the version asked now is not known: the last answer, as it was given (`granted_before`, ...)."""
        answer = rec["consent"]
        if play is None:
            return "unanswered" if answer is None else "granted_before" if answer[0] else "declined_before"
        if not play.consent.enabled:
            return "off"
        if answer is None or answer[1] != play.consent.version:
            return "unanswered"
        return "granted" if answer[0] else "declined"

    def _quota(self, pid: str, quota: Read, today: str, play: PlaySettings | None, sure: bool) -> dict | None:
        if play is not None and not play.rate_limits.enabled:
            return None
        if not quota.ok:
            return None
        entry = quota.value.get(pid)
        if entry is not None and entry["day"] != today and not sure:
            return None                           # another day than ours: the server's, or yesterday? not to be told
        used = entry if entry is not None and entry["day"] == today else {"turns": 0, "support": 0}
        return {"turns": used["turns"], "support": used["support"],
                "turns_limit": play.rate_limits.turns_per_day if play is not None else None,
                "support_limit": play.rate_limits.support_per_day if play is not None else None}

    def _row(self, pid: str, rec: dict, now: float, today: str, play, sure: bool, sessions: Read, quota: Read, turns: dict,
             layer: Read) -> dict:
        last = self._last(pid, sessions.value if sessions.ok else {}, turns)
        zone = layer.value["zone"] if layer.ok else None
        return {"id": pid, "name": safe_line(rec["name"])[:120] if rec["name"] is not None else None,
                "member": rec["member"], "zone": zone, "zone_name": self.pack.name(zone) if zone else None,
                "layer_state": layer.state, "removing": layer.ok and layer.value["removing"],
                "turns": layer.value["turns"] if layer.ok else None, "last": last,
                "online": last is not None and now - last <= ONLINE[1], "consent": self._consent(rec, play),
                "quota": self._quota(pid, quota, today, play, sure)}

    def players(self) -> dict:
        now = self.now()
        today, _, play, sure = self._today(now)
        players, sessions, quota = self.store.players(), self.store.sessions(), self.store.quota()
        out = {"state": players.state, "sessions_state": sessions.state, "quota_state": quota.state, "players": [],
               "now": now, "today": today, "unread": 0}
        if not players.ok:
            return out
        turns, out["unread"] = self._all_turns(players.value)
        for pid, rec in players.value.items():
            out["players"].append(self._row(pid, rec, now, today, play, sure, sessions, quota, turns, self.store.layer(pid)))
        return out

    def player(self, pid: str) -> dict | None:
        """One player; None when there is none of that id."""
        now = self.now()
        today, _, play, sure = self._today(now)
        players, sessions, quota = self.store.players(), self.store.sessions(), self.store.quota()
        if not players.ok:
            return {"state": players.state}
        rec = players.value.get(pid)
        if rec is None:
            return None
        found, messages, world = self.store.turns(pid), self.store.message_count(pid), self.store.world()
        turns = found.value if found.ok else []
        zones = world.value["zones"] if world.ok else {}
        row = self._row(pid, rec, now, today, play, sure, sessions, quota, {pid: turns[-1]["created"]} if turns else {},
                        self.store.layer(pid))
        return {"state": OK, "now": now, "quota_state": quota.state, "player": {
            **row, "character": rec["mark"], "created_at": rec["created_at"], "character_at": rec["character_at"], "deleted_at": rec["deleted_at"],
            "sessions": sessions.value.get(pid, (0, 0))[0] if sessions.ok else None,
            "records": len(turns) if found.ok else 0 if found.state == MISSING else None,
            "messages": messages.value["count"] if messages.ok else 0 if messages.state == MISSING else None,
            "messages_theirs": messages.value["theirs"] if messages.ok else messages.state == MISSING,
            "content_turns": self.settings.content_turns,
            "recent": [{"id": t["id"], "seq": t["seq"], "zone_name": self.pack.name(t["zone"]), "status": t["status"],
                        "reason": safe_line(t["reason"])[:60] if t["reason"] else None, "created": t["created"],
                        "seconds": t["finished"] - t["started"]
                        if t["finished"] is not None and t["started"] is not None else None}
                       for t in reversed(turns[-TURNS_LISTED:])]},
                "zones": [{"id": zid, "name": self.pack.name(zid)} for zid in sorted(zones)]}

    def character(self, pid: str) -> dict | None:
        """The `name` of a player's character as it is kept, and the `mark` that tells it from any other; None when there is
        no such player."""
        players = self.store.players()
        rec = players.value.get(pid) if players.ok else None
        return {"name": rec["name"], "mark": rec["mark"]} if rec is not None else None

    def discord_id(self, pid: str) -> str | None:
        players = self.store.players()
        rec = players.value.get(pid) if players.ok else None
        return safe_line(rec["discord_id"])[:64] if rec is not None else None

    def content(self, pid: str) -> dict:
        """What one player wrote and was told in their newest turns. The caller recorded who asks, and why, first."""
        found = self.store.turn_texts(pid, self.settings.content_turns)
        if found.state == MISSING:
            found = Read(OK, [])
        return {"state": found.state, "turns": [
            {"id": t["id"], "created": t["created"], "zone_name": self.pack.name(t["zone"]), "status": t["status"],
             "action": display_text(t["action"]),
             "narration": display_text(t["narration"]) if t["narration"] is not None else None}
            for t in reversed(found.value or [])]}

    # -- the world

    def world(self) -> dict:
        now = self.now()
        world, players, sessions = self.store.world(), self.store.players(), self.store.sessions()
        notices = self.store.announcements()
        out = {**self.status(), "state": world.state, "zones": [], "shared_flags": [], "pack": self.pack.state,
               "pack_warnings": {"count": 0, "shown": []}, "players_state": players.state, "unread": 0, "clock": None, "event": None,
               "announcements_state": notices.state,
               "announcements": [{"id": a["id"], "at": a["at"], "kind": a["kind"], "text": sources.one_line(a["text"])}
                                 for a in reversed(notices.value[-ANNOUNCEMENTS_LISTED:])] if notices.ok else []}
        if not world.ok:
            return out
        there: dict[str, list[dict]] = {}
        if players.ok:
            turns, out["unread"] = self._all_turns(players.value)
            for pid, rec in players.value.items():
                layer = self.store.layer(pid)
                if not layer.ok:
                    out["unread"] += layer.state != MISSING
                    continue
                if layer.value["removing"] or rec["name"] is None:
                    continue
                last = self._last(pid, sessions.value if sessions.ok else {}, turns)
                there.setdefault(layer.value["zone"], []).append(
                    {"id": pid, "name": safe_line(rec["name"])[:120], "last": last,
                     "online": last is not None and now - last <= ONLINE[1]})
        value = world.value
        out["pack"], out["pack_warnings"] = self.pack.matches(value["pack"]), self.pack.warnings()
        for zid in sorted({*value["zones"], *there}):
            clock = self.pack.clock(zid, value["seed"], value["minute"], value["living"].get(zid), self.server.read())
            out["clock"] = out["clock"] or clock
            out["zones"].append({"id": safe_line(zid)[:120], "name": self.pack.name(zid), "clock": clock,
                                 "flags": [safe_line(f)[:120] for f in value["zones"].get(zid, [])],
                                 "players": sorted(there.get(zid, []), key=lambda p: -(p["last"] or 0))})
        out["shared_flags"] = [safe_line(f)[:200] for f in value["shared_flags"]]
        out["event"] = self._event(value, out["pack"] == OK)
        return out

    def _event(self, value: dict, sure: bool) -> dict | None:
        """The event that is on in the world (one at a time), and which it is for a stop (`mark`); what only the pack knows of it (how long
        it lasts, where a stop leads) is there when the pack is the one the world is played with (`sure`), for another may say otherwise."""
        for zid, living in sorted(value["living"].items()):
            event = living.get("event") if isinstance(living, dict) else None
            if isinstance(event, dict) and isinstance(event.get("id"), str) and isinstance(event.get("stage"), str) \
                    and whole(event.get("since")) is not None and whole(event.get("run")) is not None:
                return {"zone": safe_line(zid)[:120], "zone_name": self.pack.name(zid), "id": safe_line(event["id"])[:120],
                        "stage": safe_line(event["stage"])[:120], "stopped": event.get("stopped") is True, "mark": event_mark(zid, event),
                        "pack": self.pack.event(zid, event, value["minute"]) if sure else None}
        return None

    # -- the model usage

    def usage(self) -> dict:
        now = self.now()
        today, _, _, sure = self._today(now)
        out = self.costs.page(today, now, sure)
        for zone in out.get("zones", []):
            zone["name"] = self.pack.name(zone["id"]) if zone["id"] else None
        return out

    def zone_ids(self) -> set[str] | None:
        world = self.store.world()
        return set(world.value["zones"]) if world.ok else None

    # -- the records

    def records(self) -> dict:
        return {"sources": [sources.list_source(one) for one in self.settings.records]}

    def record(self, source_id: str, ident: str) -> dict | None:
        one = next((s for s in self.settings.records if s.id == source_id), None)
        return sources.read_entry(one, ident) if one is not None else None
