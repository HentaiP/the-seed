#!/usr/bin/env python3
"""What players have, put by for as long as a server runs that knows no bag, and given back after (server/README.md, 「退回沒有戰鬥與背包的舊版」).

    python3 server/keep_bags.py before-wait DATA  # instead, for a server with fights but no drink_at
    python3 server/keep_bags.py aside DATA      # before the older server starts
    python3 server/keep_bags.py back DATA       # before the newer one starts again

DATA is the directory a server is given as `--data`; no server may be running on it. Python 3.9 or later, and nothing else.

`aside` writes everybody's bag, and what was sold in each zone, to <data>/play/kept-bags.json, which no server reads, and takes out of the save
what an older server does not know: those two, and a fight that is on, with its rounds (nobody lost it: it never was). Flags, dialogue and all
else stay as they are. With each bag go the marks of the turns it was made by (`sent`, `theseed_server.play_sent`: a part of a hash of each id),
for an older server drops them, and the records of those turns as they get old: without them a turn sent again within the day would be paid
once more. `back` gives each player theirs again and puts the file away, as kept-bags-<time>-<hex>.json, which nothing reads any more: whoever runs
the server deletes it with the backups. Who began anew meanwhile (a reset) gets nothing of the
character before; who has a bag already keeps that one. Both can be run again after a stop at any point: what was put by is on the disk before
anything is taken out, and is put away only when everybody has theirs.
"""

import base64
import contextlib
import hashlib
import json
import os
import sys
import time
from pathlib import Path

SCHEMA = "the-seed/kept-bags/v1"
KEPT = "kept-bags.json"


def _read(path):
    return json.loads(path.read_text("utf-8"))


def _write(path, doc, mode):
    """The file is the old one or the new one, whole and on the disk, wherever it stops. A new one that a stop left is named as a server's own
    are, and removed by the next start of one."""
    new = path.with_name(f".seed-save-{os.urandom(6).hex()}.tmp")
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
            out.flush()
            os.fsync(out.fileno())
        os.chmod(new, mode)
        os.replace(new, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(new)
        raise
    with contextlib.suppress(OSError):            # (not every system syncs a directory: Windows does not open one)
        folder = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)


def _without(living, *keys):
    """`living` without the keys an older server does not know. (An empty one it does not take either: `_put`.)"""
    return {key: value for key, value in living.items() if key not in keys}


def _put(doc, living):
    if living:
        doc["living"] = living
    else:
        doc.pop("living", None)


def _clean(state):
    """A player's state as an older server reads it: no bag, no fight and no round of one; in the state before the last turn too."""
    _put(state, _without(state.get("living", {}), "fight", "bag"))
    for zone in state.get("zones", {}).values():
        for name in ("history", "planner_history"):
            if name not in zone:
                continue
            old = zone[name]
            gone = {i for i, m in enumerate(old) if m.pop("round", False)}
            zone[name] = [m for i, m in enumerate(old) if i not in gone and i + 1 not in gone]
    if isinstance(state.get("previous"), dict):
        _clean(state["previous"])


def _together(*sent):
    """The marks of all of these that count still, for a day after their hour (`theseed_server.play_sent`), each once: hour -> the marks of
    that hour, 16 characters each, as a turn file has them."""
    hours = {}
    for some in sent:
        for hour, marks in some.items():
            if (int(hour) + 1) * 3600 + 86400 > time.time():
                hours.setdefault(hour, {}).update(dict.fromkeys(marks[i:i + 16] for i in range(0, len(marks), 16)))
    return {hour: "".join(hours[hour]) for hour in sorted(hours, key=int)}


def _mark(turn):
    return {str(int(turn["created_at"] // 3600)): base64.urlsafe_b64encode(hashlib.sha256(turn["client_turn_id"].encode()).digest())[:16].decode()}


class Data:
    def __init__(self, data):
        self.play = Path(data) / "play"
        self.world = self.play / "world"
        self.kept = self.play / KEPT
        if not (self.world / "world.json").exists():
            sys.exit(f"{self.world} 裡沒有世界檔（world.json），什麼都沒改：DATA 是不是填錯了？")
        try:                                      # (`glob` would say of a directory it cannot read that nobody is there)
            self.files = sorted(self.world / "players" / name for name in os.listdir(self.world / "players") if name.endswith(".json"))
        except OSError as failure:                # (none is no failure: everybody's character was reset)
            sys.exit(f"{self.world / 'players'} 列不出來（{failure.strerror}），不知道有誰，什麼都沒改：先看權限與磁碟，再執行一次。")
        self._nobody_else()
        self.characters = {pid: (player.get("character") or {}).get("created_at") for pid, player in _read(self.play / "players.json")["players"].items()}

    def _nobody_else(self):
        """No server runs on this directory: it holds this file for as long as it does, and none can start while this holds it
        (`theseed_server.play_admin.hold_server_lock`). Without the file none ever ran here."""
        lock = self.play / "server.lock"
        if not lock.exists():
            return
        self.held = open(lock, "r+b")
        try:
            try:
                import fcntl
            except ImportError:                   # Windows
                import msvcrt
                msvcrt.locking(self.held.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(self.held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except ImportError:
            sys.exit("這台機器查不出伺服器停了沒有，什麼都沒改：請換一台能鎖檔的機器執行。")
        except OSError:
            sys.exit("伺服器還開著，什麼都沒改：先停掉再執行。")

    def sent(self, pid, more=None):
        """The marks of every turn a player's turn file knows of, of its records too, for an older server may drop those; with `more`, those are
        put to the file's own. A file that is not there, or that no server could read (it is set aside at a start), knows of none."""
        path = self.play / "turns" / f"{pid}.json"
        try:
            doc = _read(path) if path.exists() else {"seq": 0, "turns": []}
            sent = _together(doc.get("sent", {}), *(_mark(turn) for turn in doc["turns"] if turn.get("client_turn_id")))
        except (ValueError, TypeError, KeyError, AttributeError):
            return {}
        if more:
            _write(path, {**doc, "sent": _together(doc.get("sent", {}), more)}, 0o600)
        return sent

    def changed(self, path, change):
        """Whether `change` changed the file; it is written then, and only then."""
        doc = _read(path)
        before = json.dumps(doc)
        change(doc)
        if json.dumps(doc) == before:
            return False
        _write(path, doc, path.stat().st_mode & 0o777)
        return True


def _report(message):
    try:
        print(message)
    except UnicodeEncodeError:                    # redirected to a file on a code page without Chinese
        sys.stdout.reconfigure(encoding="utf-8")
        print(message)


def aside(at):
    kept = _read(at.kept) if at.kept.exists() else {"schema": SCHEMA, "players": {}, "stock": {}}
    commits = _read(at.world / "world.json")["commits"]
    for path in at.files:
        state = _read(path)
        pid, before = state["player_id"], state.get("previous") or {}
        bags = {"bag": state.get("living", {}).get("bag"), "before": before.get("living", {}).get("bag"), "commit": state["commit"]}
        if state["commit"] != commits.get(pid) and before.get("commit") == commits.get(pid):       # (a turn that never committed: a server goes back too)
            bags["bag"] = bags["before"]
        if bags["bag"] is not None:
            kept["players"][pid] = {"character": at.characters.get(pid), **bags, "sent": at.sent(pid)}
    for zone, living in _read(at.world / "world.json").get("living", {}).items():
        if "stock" in living:
            kept["stock"][zone] = living["stock"]
    if kept["players"] or kept["stock"]:
        _write(at.kept, kept, 0o600)

    def shop(world):
        zones = {zone: _without(living, "stock") for zone, living in world.get("living", {}).items()}
        _put(world, {zone: living for zone, living in zones.items() if living})
    changed = sum(at.changed(path, _clean) for path in at.files) + at.changed(at.world / "world.json", shop)
    _report(f"收好 {len(kept['players'])} 個人的錢和東西（{KEPT}）。看過 {len(at.files)} 個玩家檔與世界檔，改了 {changed} 個。")


def back(at):
    if not at.kept.exists():
        _report(f"沒有收著的帳（{KEPT}），什麼都沒改。")
        return
    kept = _read(at.kept)
    if kept.get("schema") != SCHEMA:
        sys.exit(f"{at.kept} 不是這個工具寫的，什麼都沒改。")
    count = {"還給": 0, "已經有帳，沒有動": 0, "重置過角色，不給": 0}
    for path in at.files:
        pid = path.name[:-len(".json")]
        mine = kept["players"].pop(pid, None)
        if mine is None:
            continue
        if mine["character"] != at.characters.get(pid):
            count["重置過角色，不給"] += 1
            continue

        def give(state, mine=mine):
            same = state["commit"] == mine["commit"]       # (no turn since: what was before the last one is as it was, too)
            for some, bag in ((state, mine["bag"]), (state.get("previous"), mine["before"] if same else mine["bag"])):
                if isinstance(some, dict) and bag is not None and "bag" not in some.get("living", {}):
                    some["living"] = {**some.get("living", {}), "bag": bag}
        at.sent(pid, mine.get("sent"))
        had = "bag" in _read(path).get("living", {})
        at.changed(path, give)
        count["已經有帳，沒有動" if had else "還給"] += 1

    count["重置過角色，不給"] += len(kept["players"])     # (and nobody made anew yet)

    def shop(world):
        for zone, stock in kept["stock"].items():
            living = world.setdefault("living", {}).setdefault(zone, {})
            living.setdefault("stock", stock)
    if kept["stock"]:
        at.changed(at.world / "world.json", shop)
    away = at.kept.with_name(f"kept-bags-{time.strftime('%Y%m%d-%H%M%S')}-{os.urandom(4).hex()}.json")      # (never the name of another)
    at.kept.rename(away)
    _report("、".join(f"{what} {n} 個人" for what, n in count.items() if n or what == "還給") + f"。收著的那一份改名留在 {away.name}，確定沒問題之後要刪掉。")


def before_wait(at):
    """Keep the fight, but go back to deciding when a player can drink from its log."""
    def remove(state):
        for turn in (state, state.get("previous") or {}):
            turn.get("living", {}).get("fight", {}).pop("drink_at", None)
    changed = sum(at.changed(path, remove) for path in at.files)
    _report(f"已移除 {changed} 個玩家檔的喝藥等待欄位。")


if __name__ == "__main__":
    actions = {"aside": aside, "back": back, "before-wait": before_wait}
    if len(sys.argv) != 3 or sys.argv[1] not in actions:
        sys.exit("用法：python3 keep_bags.py aside|back|before-wait DATA（DATA 是啟動時 --data 的那個目錄）")
    actions[sys.argv[1]](Data(sys.argv[2]))
