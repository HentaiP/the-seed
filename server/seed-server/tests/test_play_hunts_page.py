#!/usr/bin/env python3
"""A foe beaten in the 3D scene, from both ends: the page's own part (clients/shell/src/hunts.js, over the bridge) against this server, with a network and
a disk that fail in between. Whatever is lost, the player has what one foe leaves once, and is not told what is not so. (It needs `node`.)

    python server/seed-server/tests/test_play_hunts_page.py
"""

from __future__ import annotations

import json
import queue
import shutil
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_play import ORIGIN  # noqa: E402
from test_play_hunts import GOT, HuntCase  # noqa: E402

from theseed.fs.saves import SaveRoot  # noqa: E402

FOE = "大石蟹"


@unittest.skipUnless(shutil.which("node"), "the page's part runs on node")
class PageCase(HuntCase):
    def setUp(self):
        super().setUp()
        self.start(hunts=True, loop=True)
        self.a = self.player("1001", "阿石")
        self.child = subprocess.Popen(["node", str(HERE / "hunts_page.mjs"), json.dumps({"base": self.base_url(), "cookie": f"__Host-seed_play={self.a.cookie}", "origin": ORIGIN})],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        self.addCleanup(self.leave)
        self.lines, self.seen = queue.Queue(), []
        threading.Thread(target=lambda: [self.lines.put(json.loads(line)) for line in self.child.stdout], daemon=True).start()
        self.until(lambda line: line.get("ready"))

    def leave(self) -> None:
        self.child.kill()
        self.child.wait()
        self.child.stdin.close()
        self.child.stdout.close()

    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def do(self, order: str, **more) -> None:
        self.child.stdin.write(json.dumps({"do": order, **more}) + "\n")
        self.child.stdin.flush()

    def until(self, done, seconds: float = 0) -> dict:
        """What happens until `done(line)`. Each time the page waits, so much time goes by for both; `seconds`: at the most."""
        gone = 0.0
        while True:
            line = self.lines.get(timeout=20)
            self.seen.append(line)
            if done(line):
                return line
            if "wait" in line:
                gone += line["wait"] / 1000
                self.clock[0] += line["wait"] / 1000
                if seconds and gone >= seconds:
                    return line
                self.do("go")

    def quiet(self) -> None:
        """Nothing more comes of what was begun (what the page reads by itself from time to time goes on)."""
        until = time.monotonic() + 0.6
        while (left := until - time.monotonic()) > 0:
            try:
                line = self.lines.get(timeout=left)
            except queue.Empty:
                return
            self.seen.append(line)
            if "status" not in line or "asked" in line:
                until = time.monotonic() + 0.6
            if "wait" in line:
                self.clock[0] += line["wait"] / 1000
                self.do("go")

    def asked(self, what: str) -> list[int]:
        return [line["status"] for line in self.seen if line.get("asked") == what]


class PageTests(PageCase):
    def fight(self) -> None:
        self.do("began", foe=FOE)
        self.until(lambda line: line.get("asked") == "+")
        self.clock[0] += 5

    def told(self) -> list[dict]:
        return [line for line in self.seen if "got" in line or "enough" in line]

    def one_and_no_more(self, *told) -> None:
        self.quiet()
        self.assertEqual((self.money(self.a), self.me(self.a)["hunts"][0]["left"], self.told()), (405, 2, list(told)))

    HAD = {"got": GOT, "left": "", "last": None}

    def test_the_answer_is_lost(self):
        self.fight()
        self.do("next", what="lost")
        self.do("beaten", foe=FOE)
        self.until(lambda line: "got" in line)
        self.one_and_no_more(self.HAD)
        self.assertEqual((self.asked("+"), self.asked("/h/won")), ([201], [200, 200]))

    def test_the_answer_is_lost_and_the_server_begins_anew(self):
        self.fight()
        self.do("next", what="lost")
        self.do("beaten", foe=FOE)
        self.until(lambda line: "wait" in line, 1)
        self.restart(hunts=True, loop=True)
        self.do("base", base=self.base_url())
        self.do("go")
        self.one_and_no_more()                                                 # (nothing is said: whether it was given only the bag says)
        self.assertEqual((self.asked("+"), self.asked("/h/won")), ([201], [200, 404]))
        self.assertEqual([line["money"] for line in self.seen if "money" in line][-1], 405)

    def failing(self, written: bool):
        real = SaveRoot.write_atomic

        def late(root, rel, data, *args, **kw):
            if written:
                real(root, rel, data, *args, **kw)
            raise OSError(5, "input/output error")
        return mock.patch.multiple(SaveRoot, write_atomic=late), mock.patch.object(type(self.service.world), "_read_player_back", return_value=None)

    def test_nobody_can_say_for_a_while_whether_it_was_written(self):
        for written in (True, False):
            with self.subTest(written=written):
                if not written:
                    self.doCleanups()
                    self.setUp()
                self.fight()
                disk, back = self.failing(written)
                with disk, back:
                    self.do("beaten", foe=FOE)
                    self.until(lambda line: len(self.asked("/h/won")) == 3)
                self.until(lambda line: "got" in line)
                self.one_and_no_more(self.HAD)
                self.assertEqual((self.asked("+"), set(self.asked("/h/won")[:3]), self.asked("/h/won")[-1]), ([201], {503}, 200))

    def test_nobody_can_ever_say_whether_it_was_written(self):
        self.fight()
        disk, back = self.failing(True)
        with disk, back:
            self.do("beaten", foe=FOE)
            self.until(lambda line: "wait" in line, 1)
        self.service.world.unsure.clear()                                      # (as when the world was opened anew)
        self.do("go")
        self.one_and_no_more()
        self.assertEqual((self.asked("+"), self.asked("/h/won")), ([201], [503, 404]))

    def test_cut_off_for_minutes_it_is_had_when_the_network_is_back(self):
        self.fight()
        self.do("cut")
        self.until(lambda line: line.get("status") == "offline")
        self.do("beaten", foe=FOE)
        self.until(lambda line: False, 300)
        self.assertEqual(self.told(), [])
        self.do("back")
        self.until(lambda line: line.get("status") == "ready")
        self.do("go")
        self.until(lambda line: "got" in line)
        self.one_and_no_more(self.HAD)
        self.assertEqual((self.asked("+"), self.asked("/h/won")), ([201], [200]))

    def test_cut_off_for_longer_than_it_is_good_for_nothing_more_is_asked(self):
        self.fight()
        self.do("cut")
        self.until(lambda line: line.get("status") == "offline")
        self.do("beaten", foe=FOE)
        self.until(lambda line: False, 570)
        self.do("back")
        self.until(lambda line: line.get("status") == "ready")
        self.do("go")
        self.quiet()
        self.assertEqual((self.money(self.a), self.asked("+"), self.asked("/h/won"), self.told()), (400, [201], [], []))

    def test_a_server_that_is_busy_for_minutes_is_waited_for(self):
        """The disk refuses for four minutes, or a turn of theirs in another window goes on for so long."""
        for what in ("disk", "turn"):
            with self.subTest(what):
                if what == "turn":
                    self.doCleanups()
                    self.setUp()
                self.fight()
                if what == "disk":
                    with mock.patch.object(SaveRoot, "write_atomic", side_effect=OSError(28, "no space")):
                        self.do("beaten", foe=FOE)
                        self.until(lambda line: False, 240)
                else:
                    self.service._hold(self.a.player_id)
                    self.do("beaten", foe=FOE)
                    self.until(lambda line: False, 240)
                    self.service._let_go(self.a.player_id)
                self.do("go")
                self.until(lambda line: "got" in line)
                self.one_and_no_more(self.HAD)
                self.assertEqual((self.asked("+"), set(self.asked("/h/won")[:-1])), ([201], {503}))
                self.assertLess(len(self.asked("/h/won")), 18)

    def test_the_answer_to_its_beginning_is_lost_on_the_way(self):
        self.do("next", what="bare", of="+")
        self.do("beaten", foe=FOE)
        self.until(lambda line: "got" in line)
        self.one_and_no_more(self.HAD)
        self.assertEqual(self.asked("+"), [201, 201])

    def test_a_new_day_goes_before_what_was_heard_the_day_before(self):
        self.left_are(1)
        self.stopper()
        self.accept = True
        self.start(hunts=True)
        self.do("base", base=self.base_url())
        self.do("read")
        self.until(lambda line: line.get("left") == 1)
        for _ in range(2):
            self.do("beaten", foe=FOE)
        self.until(lambda line: "got" in line)
        self.quiet()
        self.service.world.advance_clock(1440)
        self.do("began", foe=FOE)                                              # (as the page knows it, there is nothing to be had yet)
        self.do("read")
        self.until(lambda line: line.get("left") == 1)
        self.do("beaten", foe=FOE)
        self.until(lambda line: len([x for x in self.told() if "got" in x]) == 2)
        self.quiet()
        self.assertEqual((self.money(self.a), self.told()), (410, [{**self.HAD, "last": FOE}] * 2))

    def test_what_is_lost_of_an_answer_is_not_taken_for_nothing(self):
        self.fight()
        self.do("next", what="bare")
        self.do("beaten", foe=FOE)
        self.until(lambda line: line.get("money") == 405)
        self.one_and_no_more()

    def test_the_last_of_the_day_is_said_with_what_it_left(self):
        self.fight()
        self.do("beaten", foe=FOE)
        for n in range(2):
            self.until(lambda line: len([x for x in self.told() if "got" in x]) == n + 1)
            self.do("beaten", foe=FOE)
        self.until(lambda line: len([x for x in self.told() if "got" in x]) == 3)
        self.assertEqual([line["last"] for line in self.told()], [None, None, FOE])
        before = len(self.asked("+"))
        for _ in range(5):
            self.do("beaten", foe=FOE)
        self.quiet()
        self.assertEqual((self.told()[3:], len(self.asked("+")) - before, self.money(self.a)), ([], 0, 415))         # (it was said just now, and nobody is asked)



class DrinkTests(PageCase):
    """The same of a potion (clients/shell/src/loop.js): one is gone, the scene is told so once, and nobody drinks what they do not have."""

    def things_are(self, claw: int = 99, **more) -> None:
        super().things_are(claw, potion={"name": "回復藥水", "unit": "瓶", "heals": 80}, **more)
        (self.pack / "world-pack.yaml").write_text(self.plain + "\nnewcomer: {carries: {money: 400, potion: 2}}\n", "utf-8")

    def drink(self, n: int = 1) -> dict:
        self.do("drank", n=n)
        return self.until(lambda line: line.get("drunk") == n)

    def left(self) -> int:
        return self.me(self.a)["loop"]["potion"]["left"]

    def test_one_after_another_until_there_are_none(self):
        self.assertEqual([self.drink(n)["ok"] for n in (1, 2, 3)], [True, True, False])
        self.assertEqual((self.left(), self.asked("drinks")), (0, [200, 200]))

    def test_the_answer_is_lost_and_the_server_may_begin_anew(self):
        for anew in (False, True):
            with self.subTest(anew=anew):
                if anew:
                    self.doCleanups()
                    self.setUp()
                self.do("next", what="lost")
                self.do("drank", n=1)
                if anew:
                    self.until(lambda line: "wait" in line, 0.1)
                    self.restart(hunts=True, loop=True)
                    self.do("base", base=self.base_url())
                    self.do("go")
                self.assertTrue(self.until(lambda line: line.get("drunk") == 1)["ok"])
                self.quiet()
                self.assertEqual((self.left(), self.asked("drinks")), (1, [200, 200]))

    def test_nobody_can_say_for_a_while_whether_it_was_written(self):
        for written in (True, False):
            with self.subTest(written=written):
                if not written:
                    self.doCleanups()
                    self.setUp()
                disk, back = PageTests.failing(self, written)
                with disk, back:
                    self.do("drank", n=1)
                    self.until(lambda line: len(self.asked("drinks")) == 3)
                self.assertTrue(self.until(lambda line: line.get("drunk") == 1)["ok"])
                self.assertEqual((self.left(), set(self.asked("drinks")[:3]), self.asked("drinks")[-1]), (1, {503}, 200))

    def test_while_a_turn_of_theirs_is_written_they_do_not_wait(self):
        started, release = self.model.hold("#oil")
        turn = self.act(self.a, "#oil 我買燈油。")[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        self.assertTrue(self.drink()["ok"])                                     # (it does them good at once ...)
        self.assertEqual((self.left(), self.asked("drinks")), (2, [409]))
        release.set()
        self.wait_turn(self.a, turn)
        self.until(lambda line: line.get("asked") == "drinks" and line["status"] == 200)
        self.quiet()
        self.assertEqual((self.left(), self.money(self.a)), (1, 380))           # (... and is gone after it, once)


if __name__ == "__main__":
    unittest.main()
