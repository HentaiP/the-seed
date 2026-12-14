#!/usr/bin/env python3
"""Offline tests for World.snapshot() and World.restore(): what the engine decided round-trips, and everything that
follows from it (phase, cycles, weather, temperature, cast) comes back the same.

    python sdk/python/tests/test_world.py
"""

from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):      # run from a checkout, installed or not
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from theseed.llm import FakeText  # noqa: E402
from theseed.pack import load_zone  # noqa: E402
from theseed.session import Session  # noqa: E402
from theseed.world import SNAPSHOT_KEYS, World, speakable  # noqa: E402

EXAMPLE = REPO / "kernel" / "runtime" / "examples" / "mistweir"
ZONE = load_zone(EXAMPLE, "zones/zone-001")


def plan(beat: str, on_stage: list, flags: list) -> dict:
    return {"reply": {"player_intent": beat, "beat": beat, "progress": "推進劇情", "on_stage": on_stage, "set_flags": flags}}


def scene(narration: str, present: list, lines=(), choices=("往前走", "回頭")) -> dict:
    return {"reply": {"narration": narration, "present": present,
                      "dialogue": [{"speaker": who, "line": line} for who, line in lines], "choices": list(choices)}}


def everything(world: World) -> dict:
    """What a player can tell about a world: the state that follows from a snapshot."""
    phase, into, cycle = world.phase()
    return {"clock": world.clock_text(), "phase": (phase.id, into, cycle), "active": [p.id for p in world.active_phases()],
            "extra": world.extra_cycle_state(), "weather": world.weather(), "temperature": world.temperature(),
            "flags": sorted(world.flags), "settable": sorted(world.settable_flags()),
            "cast": [n.id for n in speakable(world)], "last_reply": world.last_reply}


class ClockTests(unittest.TestCase):
    def test_a_clock_starts_at_a_whole_minute_that_is_not_negative(self):
        zone = load_zone(EXAMPLE, "zones/zone-001")
        for bad in (-1, -90, 1.5, "25", True, None):
            with self.subTest(bad), self.assertRaises(ValueError):
                World(zone, start_minute=bad)
        self.assertEqual(World(zone, start_minute=0).minute, 0)


class SnapshotTests(unittest.TestCase):
    def played(self) -> Session:
        """Four turns over a lantern day and a half: the shallows relit by day, the ferry girl met, the beast driven off
        at night."""
        model = FakeText([plan("點亮淺灘的燈籠", [], ["mw_shallows_relit"]),
                          scene("燈籠一盞一盞亮起來，蘆葦間的水聲變得清楚。", []),
                          plan("找擺渡人", ["小芮"], []),
                          scene("小芮撐著船靠岸，篙尾的刻痕閃著水光。", ["小芮"], [("小芮", "燈是你點的？")]),
                          plan("驅離水獸", [], ["mw_beast_driven_off"]),
                          scene("火把的熱氣撲在臉上，黑影退回水裡。", []),
                          plan("守到天亮", ["艾德溫"], []),
                          scene("天色發白，艾德溫收起塔頂的燈罩。", ["艾德溫"], [("艾德溫", "油還夠。")])])
        session = Session(World(ZONE, seed=11, start_minute=25), model, minutes_per_turn=10)
        self.assertEqual(session.act("我帶燈油去淺灘把燈點亮。").flags_set, ("mw_shallows_relit",))
        self.assertTrue(session.act("我去找擺渡人。").committed)
        session.world.advance(25)                                   # into the lantern night
        self.assertEqual(session.act("我舉著火把把水獸逼回水裡。").flags_set, ("mw_beast_driven_off",))
        session.world.advance(40)                                   # past midnight: the next lantern day
        self.assertTrue(session.act("我在塔頂守到天亮。").committed)
        self.assertEqual(model.remaining(), 0)
        return session

    def test_a_snapshot_is_what_the_engine_decided_in_a_fixed_order(self):
        session = self.played()
        snap = session.world.snapshot()
        self.assertEqual(tuple(snap), SNAPSHOT_KEYS)
        self.assertEqual(snap, {"version": 1, "world_id": "mistweir-example", "zone_id": "zone-001", "seed": 11,
                                "minute": 130, "flags": ["mw_beast_driven_off", "mw_shallows_relit"],
                                "last_reply": session.world.last_reply})
        self.assertEqual(json.loads(json.dumps(snap, ensure_ascii=False)), snap)       # plain JSON data
        self.assertEqual(session.world.phase()[2], 1)                                    # a second lantern day

    def test_a_restored_world_is_the_same_world(self):
        session = self.played()
        saved = json.loads(json.dumps(session.world.snapshot(), ensure_ascii=False))
        fresh = World(ZONE)
        self.assertNotEqual(everything(fresh), everything(session.world))
        fresh.restore(saved)
        self.assertEqual(everything(fresh), everything(session.world))
        self.assertEqual(fresh.snapshot(), session.world.snapshot())
        for minutes in (5, 30, 90, 400):                           # and it goes on the same way
            fresh.advance(minutes)
            session.world.advance(minutes)
            self.assertEqual(everything(fresh), everything(session.world))

    def test_every_snapshot_of_a_run_restores(self):
        model = FakeText([plan("點燈", [], ["mw_shallows_relit"]), scene("燈亮了，水聲清楚。", []),
                          plan("等著", [], []), scene("霧慢慢散開，河面泛白。", [])])
        session = Session(World(ZONE, seed=3, start_minute=40), model, minutes_per_turn=15)
        for line in ("點燈。", "等著。"):
            result = session.act(line)
            self.assertEqual(result.world_snapshot, session.world.snapshot())
            restored = World(ZONE)
            restored.restore(result.world_snapshot)
            self.assertEqual(everything(restored), everything(session.world))

    def test_a_snapshot_that_does_not_fit_is_refused_and_changes_nothing(self):
        world = World(ZONE, seed=5, start_minute=33)
        good = world.snapshot()
        before = everything(world)
        tampered = [({**good, "zone_id": "zone-002"}, "another world or zone"),
                    ({**good, "world_id": "elsewhere"}, "another world or zone"),
                    ({**good, "version": 2}, "version"),
                    ({k: v for k, v in good.items() if k != "seed"}, "exactly the keys"),
                    ({**good, "extra": 1}, "exactly the keys"),
                    ({**good, "seed": True}, "seed"), ({**good, "seed": "5"}, "seed"),
                    ({**good, "minute": -1}, "minute"), ({**good, "minute": 1.5}, "minute"),
                    ({**good, "flags": "mw_shallows_relit"}, "flags"),
                    ({**good, "flags": ["mw_shallows_relit", "mw_shallows_relit"]}, "flags"),
                    ({**good, "flags": ["dragon_slain"]}, "declares no flag"),
                    ({**good, "flags": ["mw_shallows_relit", "mw_beast_driven_off", "mw_beast_slain"]}, "exclude each other"),
                    ({**good, "last_reply": "x" * 601}, "last reply"), ({**good, "last_reply": None}, "last reply"),
                    ([], "exactly the keys")]
        for snap, why in tampered:
            with self.subTest(why=why, snap=str(snap)[:60]):
                with self.assertRaises(ValueError) as caught:
                    world.restore(copy.deepcopy(snap))
                self.assertIn(why, str(caught.exception))
                self.assertEqual(everything(world), before)
        world.restore({**good, "minute": 200, "flags": ["mw_shallows_relit"]})
        self.assertEqual((world.minute, world.flags), (200, {"mw_shallows_relit"}))


if __name__ == "__main__":
    unittest.main()
