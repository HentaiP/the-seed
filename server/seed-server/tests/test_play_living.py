#!/usr/bin/env python3
"""What a world does by itself, as whoever runs the server sees and steers it (`seed-server play admin`), and what players read of it.

    python server/seed-server/tests/test_play_living.py
"""

from __future__ import annotations

import json
import re
import shutil
import sys
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_play import PACK, PlayCase, plan, scene  # noqa: E402

from theseed_server import play_admin  # noqa: E402


class LivingCase(PlayCase):
    """A server over a copy of the pack, which a test may write to before it starts."""

    def setUp(self):
        super().setUp()
        self.accept = False
        self.pack = self.base / "pack"
        shutil.copytree(PACK, self.pack, ignore=shutil.ignore_patterns("__pycache__"))

    def settings(self, **play):
        return replace(super().settings(**play), root=self.pack, accept_pack_change=self.accept)

    def environment(self, text: str, zone: str = "zone-a") -> None:
        path = self.pack / "zones" / zone / "environment.yaml"
        path.write_text(path.read_text("utf-8") + "\n" + text, "utf-8")

    def admin(self, name: str, **args):
        return play_admin.execute(self.service, {"command": name, **args})


class WeatherTests(LivingCase):
    def test_an_operator_gives_a_day_a_weather_and_every_player_reads_it(self):
        self.environment('special_weather:\n  - {id: "still_clear", note: "一點風也沒有"}\n')
        self.start()
        a = self.player("1001", "阿石")
        before = self.admin("world")
        self.assertEqual((before["day"], sorted(before["zones"])), (1, ["zone-a", "zone-b"]))
        self.assertNotEqual(before["zones"]["zone-a"]["weather"], "still_clear")
        self.assertEqual(self.admin("weather", zone="zone-a", day="today", weather="still_clear"),
                         {"zone": "zone-a", "day": 1, "weather": "still_clear"})
        self.assertEqual(self.admin("weather", zone="zone-a", day="+2", weather="still_clear")["day"], 3)
        view = a.call("GET", "/play/v1/world")[3]
        self.assertEqual((view["world"]["weather"], view["here"]["weather"]), ("still_clear", "still_clear"))
        self.assertEqual(self.admin("world")["zones"]["zone-a"]["weather"], "still_clear")
        self.admin("weather", zone="zone-a", day="1", weather="-")
        self.assertEqual(self.admin("world"), before)

    def test_what_is_refused_says_why_and_changes_nothing(self):
        self.start()
        for args, said in (({"zone": "zone-x", "day": "1", "weather": "salt_haze"}, "no such zone"),
                           ({"zone": "zone-a", "day": "soon", "weather": "salt_haze"}, "the day is its number"),
                           ({"zone": "zone-a", "day": "0", "weather": "salt_haze"}, "this day or to one that is to come"),
                           ({"zone": "zone-a", "day": "1", "weather": "snow"}, "no such weather")):
            with self.subTest(said), self.assertRaisesRegex(ValueError, said):
                self.admin("weather", **args)
        self.assertEqual(self.service.world.committed_layer().living, {})


CALL, SAFE = "入夜以後請不要靠近石階。", "石階可以走了。"
STILL = {"schema": "the-seed/world-event/v1", "event_id": "still-water", "title": "水不動的那幾天", "stages": [
    {"id": "signs", "minutes": 100, "signs": [{"say": "水面平得像鏡子。"}]},
    {"id": "alarm", "minutes": 200, "signs": [{"say": "水面底下有什麼繞著船底轉。"}], "announce": CALL},
    {"id": "after", "minutes": 100, "closing": True, "signs": [{"say": "水又開始拍石階了。"}], "announce": SAFE}]}


class EventTests(LivingCase):
    """An operator begins an event and stops it with one word; players read what it announces, and no more of it than they can see."""

    def setUp(self):
        super().setUp()
        folder = self.pack / "zones" / "zone-a" / "events"
        folder.mkdir()
        (folder / "still-water.yaml").write_text(json.dumps(STILL, ensure_ascii=False), "utf-8")
        (folder.parent / "quests" / "watch.md").write_text(
            '---\nquest_id: "watch"\ntitle: "守住石階"\ntype: "main_story"\nzone_id: "zone-a"\nduring: ["still-water/alarm"]\n'
            'flag_rules:\n  steps_kept: {trigger: "玩家攔住要下水的人"}\n---\n\n攔住人就好。\n', "utf-8")

    def announced(self, client) -> list[str]:
        return [item["text"] for item in client.call("GET", "/play/v1/announcements")[3]["items"]]

    def test_begun_seen_and_stopped(self):
        self.start()
        a = self.player("1001", "阿石")
        world = self.admin("world")
        self.assertEqual((world["event"], world["events"]), (None, [{"zone": "zone-a", "event": "still-water", "title": STILL["title"], "ended": None}]))
        self.assertEqual(self.admin("event-start", event="still-water"),
                         {"zone": "zone-a", "event": "still-water", "stage": "signs", "counts": {}, "left": 100, "stopped": False})
        self.assertEqual(self.announced(a), [])
        self.assertNotIn("守住石階", a.call("GET", "/play/v1/me")[3]["me"]["opening"]["quests"])
        self.service.world.advance_clock(100)                                 # as the server's clock does, whoever is there
        self.assertEqual(self.announced(a), [CALL])
        self.assertIn("守住石階", a.call("GET", "/play/v1/me")[3]["me"]["opening"]["quests"])
        self.assertEqual(a.call("GET", "/play/v1/world")[3]["world"]["highlights"][-1]["text"], CALL)
        self.assertEqual(self.admin("event-stop")["event"]["stage"], "after")
        self.assertEqual(self.announced(a), [CALL, SAFE])
        self.assertNotIn("守住石階", a.call("GET", "/play/v1/me")[3]["me"]["opening"]["quests"])
        self.assertEqual(self.admin("event-stop"), {"event": None})
        self.assertEqual(self.admin("world")["events"][0]["ended"], "stopped")
        for name, args, said in (("event-stop", {}, "no event is on"), ("event-start", {"event": "still-water"}, "was here already"),
                                 ("event-start", {"event": "zone-b/still-water"}, "no such event")):
            with self.assertRaisesRegex(ValueError, said):
                self.admin(name, **args)
        everything = json.dumps([a.call("GET", path)[3] for path in ("/play/v1/me", "/play/v1/world", "/play/v1/announcements")], ensure_ascii=False)
        for hidden in ("still-water", STILL["title"], "alarm"):
            self.assertNotIn(hidden, everything)

    def test_a_line_that_names_who_is_not_known_yet_is_read_by_nobody(self):
        """Neither when it is announced nor, once the pack has somebody wait, from what was announced before."""
        self.start()
        a = self.player("1001", "阿石")
        self.admin("event-start", event="still-water")
        self.service.world.advance_clock(100)
        self.assertEqual(self.announced(a), [CALL])
        card = self.pack / "zones" / "zone-b" / "npcs" / "npc-stair.md"
        card.parent.mkdir(exist_ok=True)
        text = (self.pack / "zones" / "zone-a" / "npcs" / "npc-harbor-keeper.md").read_text("utf-8")
        card.write_text(text.replace("npc-harbor-keeper", "npc-stair").replace("老船家", "石階").replace('aliases: ["船家"]', "aliases: []").replace(
            "is_ai_npc: true\n", 'is_ai_npc: true\nappears_when: {requires_flags: ["tide_message_delivered"]}\n'), "utf-8")
        self.stopper()
        self.accept = True
        self.start()
        a = self.login("1001")
        self.admin("event-stop")
        read = [a.call("GET", path)[3] for path in ("/play/v1/announcements", "/play/v1/world")]
        self.assertEqual([item["text"] for item in read[0]["items"]], ["世界發生了變化", "石燈港發生了變化"])
        self.assertNotIn("石階", json.dumps(read, ensure_ascii=False))

    def test_it_goes_on_after_the_server_was_started_again(self):
        self.start()
        a = self.player("1001", "阿石")
        self.admin("event-start", event="zone-a/still-water")
        self.service.world.advance_clock(150)
        before = self.admin("world")["event"]
        self.restart()
        a = self.login("1001")
        self.assertEqual((self.admin("world")["event"], self.announced(a)), (before, [CALL]))
        self.service.world.advance_clock(250)
        self.assertEqual((self.admin("world")["event"], self.admin("world")["events"][0]["ended"]), (None, "over"))
        self.assertEqual(self.announced(a), [CALL, SAFE])


class StopTests(LivingCase):
    """A stop a page gave is for the event the page showed, and is asked and done in one change of the world."""

    def setUp(self):
        super().setUp()
        folder = self.pack / "zones" / "zone-a" / "events"
        folder.mkdir()
        sign = {"minutes": 100, "signs": [{"say": "水面平得像鏡子。"}]}
        for name, more in (("first", {"starts": {"from_day": 1}, "stages": [{"id": "a", **sign, "done_when": {"flags": ["harbor_bell_rung"]}}]}),
                           ("second", {"starts": {"from_day": 1, "requires_flags": ["harbor_bell_rung"]}, "stages": [{"id": "a", **sign}]}),
                           ("again", {"repeatable": True, "stages": [{"id": "a", **sign}]})):
            (folder / f"{name}.yaml").write_text(json.dumps({"schema": "the-seed/world-event/v1", "event_id": name, "title": name, "rest_minutes": 1440 if name == "again" else 0,
                                                             **more}, ensure_ascii=False), "utf-8")

    def mark(self) -> str:
        return next(play_admin.event_mark(zid, living["event"]) for zid, living in self.service.world.committed_layer().living.items() if "event" in living)

    def stop(self, mark: str):
        return self.admin("event-stop", only={"event": mark})

    def test_a_stop_and_a_turn_at_its_commit_never_wait_for_each_other(self):
        """Two threads, the real locks: a player's turn is at its commit check, the world lock held, when the operator's word comes. Then the
        turn takes the service lock, which the stop must not hold while it waits for the world."""
        self.start()
        a = self.player("1001", "阿石")
        service, mark = self.service, self.mark()
        at_check, asked, stuck, said = threading.Event(), threading.Event(), [], []
        real = service._commit_check

        def check(turn, *args):
            at_check.set()
            asked.wait(5)
            time.sleep(0.3)                       # (the stop waits for a lock by now, whichever)
            if not service.lock.acquire(timeout=5):
                stuck.append("the service lock is held by who waits for the world")
                return "stuck"
            try:
                return real(turn, *args)
            finally:
                service.lock.release()
        service._commit_check = check
        turn = self.act(a, "#look 看看")[3]["turn"]["id"]
        self.assertTrue(at_check.wait(10))

        def stop():
            asked.set()
            said.append(self.stop(mark))
        thread = threading.Thread(target=stop, daemon=True)
        thread.start()
        thread.join(15)
        self.assertEqual((stuck, thread.is_alive(), said), ([], False, [{"event": None}]))
        self.assertEqual(self.wait_turn(a, turn)["status"], "committed")

    def test_the_event_that_began_while_the_word_was_on_its_way_stays(self):
        """Its check and its work are one: a turn that ends the first event, and begins the second, right after the command was judged."""
        self.start()
        a = self.player("1001", "阿石")
        mark, real = self.mark(), self.service.stop_event

        def between(*args):
            self.assertEqual(self.play_turn(a, "我敲鐘 #bell")["status"], "committed")
            return real(*args)
        self.service.stop_event = between
        with self.assertRaisesRegex(ValueError, "^event_changed: "):
            self.stop(mark)
        self.assertEqual(self.admin("world")["event"]["event"], "second")

    def test_one_begun_again_in_the_same_minute_is_not_the_one_on_the_old_page(self):
        self.start()
        self.admin("event-stop")
        self.admin("event-start", event="again")
        old = self.mark()
        self.stop(old)
        self.admin("event-start", event="again")
        self.assertNotEqual(self.mark(), old)
        with self.assertRaisesRegex(ValueError, "^event_changed: "):
            self.stop(old)
        self.restart()                            # (and a save says which time it is)
        with self.assertRaisesRegex(ValueError, "^event_changed: "):
            self.stop(old)
        self.assertEqual(self.stop(self.mark()), {"event": None})


class ReadByEverybodyTests(LivingCase):
    """What an author wrote for a time that has not come, or of somebody not everybody knows, is on no page a player can open."""

    PAGES = ("me", "world", "announcements", "npcs", "turns", "session")

    def write(self, name: str, text: str) -> None:
        path = self.pack / "zones" / "zone-a" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, "utf-8")

    def event(self, *stages: dict, **more) -> None:
        self.write("events/storm.yaml", json.dumps({"schema": "the-seed/world-event/v1", "event_id": "storm", "title": "MKtitle",
                                                    "stages": [{"minutes": 100, "signs": [{"say": "水面平得像鏡子。"}], **stage} for stage in stages], **more}, ensure_ascii=False))

    def quest(self, name: str, title: str, front: str, body: str) -> None:
        self.write(f"quests/{name}.md", f'---\nquest_id: "{name}"\ntitle: "{title}"\ntype: "side_story"\nzone_id: "zone-a"\n{front}---\n\n{body}\n')

    def keeper(self, name: str, who: str, front: str) -> None:
        text = (self.pack / "zones" / "zone-a" / "npcs" / "npc-harbor-keeper.md").read_text("utf-8")
        self.write(f"npcs/{name}.md", text.replace("npc-harbor-keeper", name).replace("老船家", who).replace('aliases: ["船家"]', "aliases: []").replace(
            "石燈港的船家", "MKmonkrole").replace("is_ai_npc: true\n", "is_ai_npc: true\n" + front))

    def pages(self, client) -> str:
        read = [client.call("GET", f"/play/v1/{page}") for page in self.PAGES]
        self.assertEqual([answer[0] for answer in read], [200] * len(read))
        return json.dumps([answer[3] for answer in read], ensure_ascii=False)

    def texts(self, client) -> list[str]:
        return [item["text"] for item in client.call("GET", "/play/v1/announcements")[3]["items"]]

    def says(self, tag: str, flag: str) -> None:
        self.model.scripts[tag] = (plan("做這件事", [], [flag]), scene("事情做完了，手心還是熱的。"))

    def test_a_flag_two_quests_share_never_says_the_title_of_the_one_that_is_still_to_come(self):
        self.event({"id": "calm"}, {"id": "alarm"})
        self.quest("gate", "關好閘門", "", "把門關上。\n\nworld_flag.gate_barred = true")
        self.quest("inner", "內庭的密道", 'prerequisites: ["relic_found"]\n', "找路。\n\nworld_flag.gate_barred = true")
        self.quest("storm", "風暴摧毀北橋", 'during: ["storm/alarm"]\nflag_rules:\n  gate_barred: {scope: "world", trigger: "暴風裡抵住閘門"}\n', "抵住。")
        self.start()
        self.says("#gate", "gate_barred")
        a = self.player("1001", "阿石")
        self.admin("event-start", event="storm")
        self.assertEqual(self.play_turn(a, "我把閘門關上 #gate")["status"], "committed")
        self.assertEqual(self.texts(a), ["石燈港：「關好閘門」有了新的進展"])
        for later in ("風暴摧毀北橋", "內庭的密道"):
            self.assertNotIn(later, self.pages(a))
        self.restart()
        a = self.login("1001")
        self.assertEqual(self.texts(a), ["石燈港：「關好閘門」有了新的進展"])

    def test_a_look_at_the_world_reads_the_ten_it_shows_and_works_out_what_may_be_said_once_for_a_layer(self):
        """However many announcements there are, for the service lock is held meanwhile."""
        self.event({"id": "calm"}, {"id": "alarm"})
        self.quest("gate", "關好閘門", 'during: ["storm/alarm"]\nflag_rules:\n  gate_barred: {scope: "world", trigger: "抵住閘門"}\n', "把門關上。")
        self.start()
        a = self.player("1001", "阿石")
        for n in range(300):
            self.service._announce("world_event", "石燈港：「關好閘門」有了新的進展" if n % 2 else "石燈港發生了變化")
        read, said, real = [], [], (self.service._announced, self.service._said_of)
        look = lambda: [one["text"] for one in a.call("GET", "/play/v1/world")[3]["world"]["highlights"]]                   # noqa: E731
        with mock.patch.object(self.service, "_announced", lambda item: (read.append(item), real[0](item))[1]), \
                mock.patch.object(self.service, "_said_of", lambda *of: (said.append(of), real[1](*of))[1]):
            self.assertEqual(look(), ["石燈港發生了變化"] * 10)                 # (nobody may be told of that quest yet)
            self.assertEqual(len(read), 10)
            worked = len(said)
            self.assertEqual((look(), len(said)), (["石燈港發生了變化"] * 10, worked))
        self.admin("event-start", event="storm")
        self.service.world.advance_clock(100)
        self.assertEqual(look(), ["石燈港發生了變化", "石燈港：「關好閘門」有了新的進展"] * 5)              # and of another layer anew

    def test_who_left_for_one_player_is_called_by_no_announcement(self):
        self.keeper("npc-stair", "白鷺僧", 'appears_when: {until_flags: ["lantern_lit"], afterwards: "回山上去了"}\n')
        self.event({"id": "calm"}, {"id": "alarm", "announce": "白鷺僧在碼頭。"})
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.assertEqual(self.play_turn(a, "我點燈 #lit")["status"], "committed")
        self.admin("event-start", event="storm")
        self.service.world.advance_clock(100)
        for client in (a, b):
            self.assertEqual(self.texts(client), ["石燈港發生了變化"])

    def test_every_page_at_every_moment_has_the_marks_of_that_moment_alone(self):
        order = ("one", "two", "three")
        self.event(*({"id": s, "signs": [{"say": f"MK{s}sign"}], "announce": f"MK{s}call", "weather": f"w{s}", "done_when": {"counts": [f"n{s}"]},
                      "routine": {f"{s}a": {"name": f"MK{s}gname", "say": f"MK{s}gsay"}},
                      "npcs": {"npc-harbor-keeper": {"doing": f"MK{s}doing", "knows": [f"MK{s}knows"]}}} for s in order),
                   counts={f"n{s}": {"name": f"MK{s}count", "goal": 9, "flags": ["relic_found"]} for s in order}, traces=[{"say": "MKtrace"}])
        self.environment("special_weather:\n" + "".join(f'  - {{id: "w{s}", note: "MK{s}note"}}\n' for s in order))
        for s in order:
            self.quest(f"q{s}", f"MK{s}qtitle", f'during: ["storm/{s}"]\nafterwards: {{lit_{s}: "MK{s}after"}}\nflag_rules:\n'
                       f'  lit_{s}: {{scope: "world", trigger: "MK{s}trigger"}}\n', f"MK{s}qbody")
        self.quest("late", "MKlateqtitle", 'prerequisites: ["lantern_lit"]\nflag_rules:\n  late: {trigger: "MKlatetrigger"}\n', "MKlateqbody")
        self.keeper("npc-stair", "MKmonkname", 'appears_when: {requires_flags: ["lantern_lit"]}\n')
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        marks = lambda client: set(re.findall(r"MK(?:one|two|three|late|monk|title|trace)[a-z]*", self.pages(client)))                      # noqa: E731
        for tag, who in (("#keeper", "老船家"), ("#monk", "MKmonkname")):
            self.model.scripts[tag] = (plan("打個招呼", [who], []), scene("對方點了點頭。", [who], [(who, "來了啊。")]))
        self.assertEqual(self.play_turn(a, "我打招呼 #keeper")["status"], "committed")
        self.assertIn("老船家", self.pages(a))
        self.assertEqual(marks(a), set())
        self.admin("event-start", event="storm")
        said = {"MKonecall"}
        for s in order:
            if s != "one":
                self.service.world.advance_clock(100)
                said.add(f"MK{s}call")
            self.assertEqual(marks(a) | {f"MK{s}qtitle"}, said | {f"MK{s}qtitle"})
            self.says(f"#{s}", f"lit_{s}")
            self.assertEqual(self.play_turn(b, f"我做 #{s}")["status"], "committed")
            said.add(f"MK{s}qtitle")                                                                  # that it went on is said to everybody
            self.assertEqual(marks(a), said)
        self.service.world.advance_clock(100)
        self.assertEqual(marks(a), said)
        self.assertEqual(self.play_turn(b, "我點燈 #lit")["status"], "committed")
        self.assertEqual(marks(a), said)
        self.assertEqual(self.play_turn(b, "我打招呼 #monk")["status"], "committed")
        self.assertEqual((marks(a), marks(b) - said), (said, {"MKmonkname"}))


if __name__ == "__main__":
    unittest.main()
