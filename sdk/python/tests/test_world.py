#!/usr/bin/env python3
"""Offline tests for World.snapshot() and World.restore(): what the engine decided round-trips, and everything that
follows from it (phase, cycles, weather, temperature, cast) comes back the same.

    python sdk/python/tests/test_world.py
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import math
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):      # run from a checkout, installed or not
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from theseed.core.errors import PackError  # noqa: E402
from theseed.core.limits import ValidationLimits  # noqa: E402
from theseed.core.sections import SEC_ROSTER, SEC_STATE  # noqa: E402
from theseed.llm import FakeText  # noqa: E402
from theseed.pack import load_zone, validate_zone  # noqa: E402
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


class ValidityTests(unittest.TestCase):
    """Whether a zone is valid is whether any error was found (`error_total`), never whether a message was kept: a zone
    validated with no room for messages (max_zone_errors=0) is invalid wherever a verdict is made - the result,
    load_zone, World, the zone's magic system, seed validate, seed play and seed preview, the runtime's --zone, the probe
    and the MCP tools (the server's health: server/seed-server/tests/test_server.py). A copy without the error is the
    control: the same verdicts say valid."""

    ZERO = ValidationLimits(max_zone_errors=0)

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.packs = {}
        for name, error in (("valid", ""), ("invalid", "mood: grim\n")):
            pack = Path(tmp.name) / name
            shutil.copytree(EXAMPLE, pack)
            manifest = pack / "world-pack.yaml"
            manifest.write_text(manifest.read_text(encoding="utf-8").replace('magic_system: "none"',
                                                                             'magic_system: "elemental"'), encoding="utf-8")
            env = pack / "zones" / "zone-001" / "environment.yaml"
            env.write_text(env.read_text(encoding="utf-8") + error, encoding="utf-8")     # an unknown key: one error
            cls.packs[name] = pack
        cls.script = Path(tmp.name) / "actions.txt"
        cls.script.write_text("", encoding="utf-8")

    def test_the_result_load_zone_world_and_the_magic_system(self):
        for name, valid in (("valid", True), ("invalid", False)):
            with self.subTest(name):
                result = validate_zone(self.packs[name], "zones/zone-001", limits=self.ZERO)
                self.assertEqual((result.zone.errors, result.error_total > 0, result.ok, result.zone.valid),
                                 ([], not valid, valid, valid))
                self.assertEqual(result.zone.magic_system, "elemental" if valid else "none")
                if valid:
                    World(result.zone)
                    load_zone(self.packs[name], "zones/zone-001", limits=self.ZERO)
                    continue
                with self.assertRaises(ValueError):
                    World(result.zone)
                with self.assertRaises(PackError) as caught:
                    load_zone(self.packs[name], "zones/zone-001", limits=self.ZERO)
                self.assertEqual((caught.exception.errors, caught.exception.total > 0), ([], True))

    def command(self, module, *argv: str) -> tuple[int, str, str]:
        """`seed ARGV` in process (its parser and handler), every validation it makes under ZERO."""
        from theseed.cli import commands, runtime
        from theseed.probe import boundary
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(runtime, "ValidationLimits", lambda: self.ZERO), \
                mock.patch.object(boundary, "ValidationLimits", lambda: self.ZERO), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            if module == "runtime":
                code = runtime.main(list(argv))
            else:
                ap = commands.build_parser()
                args = ap.parse_args(list(argv))
                code = args.handler(args, args.parser)
        return code, out.getvalue(), err.getvalue()

    def test_the_command_line_and_the_probe(self):
        for name, valid in (("valid", True), ("invalid", False)):
            pack = self.packs[name]
            zone = str(pack / "zones" / "zone-001")
            runs = {"seed validate": ("seed", "validate", zone, "--pack-root", str(pack)),
                    "seed play": ("seed", "play", zone, "--pack-root", str(pack), "--script", str(self.script),
                                  "--base-url", "http://127.0.0.1:9/v1", "--model", "m"),
                    "seed preview": ("seed", "preview", zone, "--pack-root", str(pack)),
                    "seed_runtime.py --zone": ("runtime", "--zone", zone, "--pack-root", str(pack), "--dry-run"),
                    "seed probe": ("seed", "probe", zone, "--pack-root", str(pack), "--dry-run")}
            for label, (module, *argv) in runs.items():
                with self.subTest(pack=name, command=label):
                    code, out, err = self.command(module, *argv)
                    if valid:
                        self.assertNotIn("does not match the Seed formats", err)
                        continue
                    self.assertEqual(code, 2, out + err)
                    self.assertIn("does not match the Seed formats", err)
                    self.assertIn("1 error is not listed", err)                    # the count, when no message was kept
                    self.assertNotIn("⚡", out)                                      # nothing was played or probed

    def test_the_mcp_tools(self):
        from theseed.mcp import tools
        for name, valid in (("valid", True), ("invalid", False)):
            with self.subTest(name), mock.patch.object(tools, "LIMITS", self.ZERO):
                served = tools.SeedTools(self.packs[name])
                try:
                    summary, _ = served.tool_validate_zone({"path": "zones/zone-001"})
                    audited, _ = served.tool_audit_pack({"path": "."})
                finally:
                    served.close()
                self.assertEqual((summary["ok"], audited["ok"]), (valid, valid))
                if not valid:
                    self.assertEqual(audited["exit_status"], 1)


class ClockTests(unittest.TestCase):
    def test_a_clock_starts_at_a_whole_minute_that_is_not_negative(self):
        zone = load_zone(EXAMPLE, "zones/zone-001")
        for bad in (-1, -90, 1.5, "25", True, None, 2 ** 53 + 1, 10 ** 40):
            with self.subTest(bad), self.assertRaises(ValueError):
                World(zone, start_minute=bad)
        self.assertEqual([World(zone, start_minute=n).minute for n in (0, 2 ** 53)], [0, 2 ** 53])


def strict_json(text: str):
    """`text` decoded as JSON allows nothing but JSON: NaN, Infinity and -Infinity are refused."""
    def refuse(constant):
        raise ValueError(f"{constant} is not JSON")
    return json.loads(text, parse_constant=refuse)


class TemperatureTests(unittest.TestCase):
    """The temperature is a finite number: the phase's range interpolated, held between its two ends, then rounded to a
    tenth (so up to 0.05 outside an end that is no tenth), whatever finite ends the pack gives and whatever the minute:
    the difference of two finite ends can overflow a float, and the state a request carries must stay strict JSON."""

    BIG = "1.7976931348623157e+308"        # the largest finite float, as YAML writes one
    RANGES = ((f"-{BIG}", BIG), (BIG, f"-{BIG}"), (f"-{BIG}", f"-{BIG}"), (BIG, BIG), ("0", BIG), (f"-{BIG}", "0"),
              ("-1.0e+308", "1.0e+308"), ("9.0e+307", "-9.0e+307"), ("-1.5e+308", "1.0e+308"),
              ("5.0e-324", "-5.0e-324"), ("-40", "60"), ("12", "15"))
    MINUTES = (0, 1, 10, 19, 20, 37, 54, 89, 90, 1_000_045)     # phase starts and ends, halfway, the next cycle, far on

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.pack = Path(tmp.name) / "pack"
        shutil.copytree(EXAMPLE, cls.pack)
        cls.env = cls.pack / "zones" / "zone-001" / "environment.yaml"
        cls.original = cls.env.read_text(encoding="utf-8")

    def zone_with_range(self, low: str, high: str):
        """The example zone with every phase of its cycle running from `low` to `high`."""
        text, count = re.subn(r"temp_c_range: \[[^\]]*\]", f"temp_c_range: [{low}, {high}]", self.original)
        self.assertEqual(count, 4)
        self.env.write_text(text, encoding="utf-8")
        return load_zone(self.pack, "zones/zone-001")

    def test_the_temperature_and_the_state_stay_finite_for_every_finite_range(self):
        for low, high in self.RANGES:
            zone = self.zone_with_range(low, high)
            ends = sorted(p.temp_range for p in zone._primary)[0]
            for minute in self.MINUTES:
                with self.subTest(range=(low, high), minute=minute):
                    world = World(zone, start_minute=minute)
                    temperature = world.temperature()
                    self.assertTrue(math.isfinite(temperature), temperature)
                    self.assertGreaterEqual(temperature, min(ends) - 0.05)
                    self.assertLessEqual(temperature, max(ends) + 0.05)
                    request = Session(world, None).preview("我看看四周。")["planner"]["messages"][-1]["content"]
                    block = request.split(SEC_STATE + "\n", 1)[1].split("\n" + SEC_ROSTER, 1)[0]
                    self.assertEqual(strict_json(block)["氣溫_c"], temperature)

    def test_a_phase_too_long_for_its_share_to_be_exact_stays_within_its_range(self):
        """In a phase of 10**17 minutes the share of it its last minute stands for rounds to 1.0, and the interpolation
        can then round past an end of a range near 1e300 by far more than a tenth: the temperature is held to the range."""
        first = "duration_min: 20, temp_c_range: [12, 15]"
        self.assertEqual(self.original.count(first), 1)
        long = 10 ** 17
        for low, high in (("9.187336568287921e+299", "-1.3374609259778641e+299"),
                          ("-5.866172969789282e+299", "6.042315493115314e+299"), ("12", "15")):
            with self.subTest(range=(low, high)):
                self.env.write_text(self.original.replace(first, f"duration_min: {long}, temp_c_range: [{low}, {high}]"),
                                    encoding="utf-8")
                zone = load_zone(self.pack, "zones/zone-001")
                ends = zone._primary[0].temp_range
                world = World(zone)
                world.minute = long - 1                 # (no clock starts there, nor is saved so)
                temperature = world.temperature()
                self.assertTrue(min(ends) <= temperature <= max(ends), (ends, temperature))

    def test_the_temperature_is_held_to_its_range_and_then_rounded_to_a_tenth(self):
        """The rounding comes last: a range whose ends are no tenths reports the tenth nearest to the value held between
        them, which can lie outside the range by up to 0.05 degrees ([0.01, 0.02] reports 0.0 all day)."""
        for low, high, only in (("0.01", "0.02", 0.0), ("0.06", "0.07", 0.1), ("-0.04", "-0.01", 0.0),
                                ("12.04", "12.06", None)):
            zone = self.zone_with_range(low, high)
            ends = zone._primary[0].temp_range
            for minute in self.MINUTES:
                with self.subTest(range=(low, high), minute=minute):
                    temperature = World(zone, start_minute=minute).temperature()
                    self.assertEqual(temperature, round(temperature, 1))                     # a tenth
                    self.assertLessEqual(min(ends) - 0.05 - 1e-9, temperature)
                    self.assertLessEqual(temperature, max(ends) + 0.05 + 1e-9)
                    if only is not None:
                        self.assertEqual(temperature, only)

    def test_an_ordinary_range_is_interpolated_as_before(self):
        zone = self.zone_with_range("12", "15")
        self.assertEqual([World(zone, start_minute=m).temperature() for m in (0, 5, 10, 19, 20, 37)],
                         [12.0, 12.8, 13.5, 14.8, 12.0, 13.5])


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
                    ({**good, "minute": -1}, "minute"), ({**good, "minute": 1.5}, "minute"), ({**good, "minute": 2 ** 53 + 1}, "minute"),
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
