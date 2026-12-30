#!/usr/bin/env python3
"""The rules a whole world pack is held to (RFC-0002 §2.5, RFC-0003 §2.2 and §2.5): prerequisites followed from zone to
zone until both flags of an exclusive pair are met, what a `scope: world` flag on the way changes for a pair of player
flags, loops across zones, main cycles of one length, and no world pack inside another.

The packs are written by the tests, a few small zones each.

    python sdk/python/tests/test_pack_wide.py
"""

from __future__ import annotations

import json
import os
import random
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for _src in reversed([str(p) for p in sorted(HERE.parent.glob("*/src"))]):
    if _src not in sys.path:
        sys.path.insert(0, _src)

from theseed.core.limits import ValidationLimits  # noqa: E402
from theseed.core.types import Npc, Phase, Quest, Zone  # noqa: E402
from theseed.pack import analysis  # noqa: E402
from theseed.pack.analysis import cross_validate, cross_zone_prerequisites, cross_zone_validate  # noqa: E402
from theseed.pack.auditing import audit, run_audit  # noqa: E402
from theseed.fs import SaveRoot  # noqa: E402
from theseed.session import Session  # noqa: E402
from theseed.session.save import SaveGame  # noqa: E402
from theseed.session.shared import SharedWorld, SharedWorldError  # noqa: E402
from theseed.world import World, pack_of_zone, speakable, zones_of_pack  # noqa: E402
from theseed.world.pack import PackZonesError  # noqa: E402

MANIFEST = 'world_id: "pack-wide-example"\ndisplay_name: "t"\nruleset:\n  magic_system: "none"\n'
ENVIRONMENT = """atmosphere:
  temperature_c: 17
hearing:
  layers: ["water"]
touch:
  ground_materials: ["stone"]
smell:
  primary_notes: ["oil"]
"""


def npc_card(npc_id: str, requires: list[str]) -> str:
    return (f"# NPC\n\n```yaml\nnpc_id: {npc_id}\nname: {npc_id.upper()}\nappears_when:\n  requires_flags: "
            f"{json.dumps(requires)}\npersona:\n  speech_style: 短句\n  knowledge_scope:\n    knows: [x]\n"
            "    does_not_know: [y]\n  daily_routine:\n    afternoon: 在市場\n```\n")


def bare_zone(zid: str, rules: dict, npcs: dict, shared: dict[str, str]) -> Zone:
    """A zone made without files, for the analysis alone: `npcs` maps an NPC id to its `appears_when` flags."""
    cards = [Npc(Path(f"{i}.md"), i, i.upper(), "", [], needs,
                 {"daily_routine": {"morning": "x"}, "knowledge_scope": {"knows": ["a"], "does_not_know": ["b"]}})
             for i, needs in npcs.items()]
    zone = Zone(Path("p/zones") / zid, Path("p"), {"shared_flags": {f: {"owner": z} for f, z in shared.items()}}, {}, "",
                {"zone_id": zid}, cards, [Quest(Path("q.md"), {}, "", list(rules), rules)], [])
    zone._primary, zone._extra = [Phase("morning", "m", 60, (1.0, 2.0))], []
    return zone


class PackCase(unittest.TestCase):
    """Packs of small zones: `write({"zone-a": {"flags": {flag: rule}, "npcs": {id: requires}}}, shared)`."""

    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="theseed-wide-")))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.pack = self.base / "pack"

    def write(self, zones: dict, shared: dict[str, str] | None = None) -> Path:
        shutil.rmtree(self.pack, ignore_errors=True)
        self.pack.mkdir()
        manifest = MANIFEST
        if shared:
            manifest += "shared_flags:\n" + "".join(f'  {f}: {{owner: "{z}"}}\n' for f, z in shared.items())
        (self.pack / "world-pack.yaml").write_text(manifest, encoding="utf-8")
        for zid, spec in zones.items():
            zone = self.pack / "zones" / zid
            (zone / "quests").mkdir(parents=True)
            (zone / "npcs").mkdir()
            (zone / "environment.yaml").write_text(f'zone_id: "{zid}"\n{ENVIRONMENT}{spec.get("env", "")}',
                                                   encoding="utf-8")
            rules = "".join(f"  {flag}: {json.dumps(rule)}\n" for flag, rule in spec["flags"].items())
            (zone / "quests" / "q.md").write_text(f"---\nflag_rules:\n{rules}---\n\n# q\n", encoding="utf-8")
            for npc_id, requires in spec.get("npcs", {}).items():
                (zone / "npcs" / f"{npc_id}.md").write_text(npc_card(npc_id, requires), encoding="utf-8")
        return self.pack

    def refused(self, *lines: str) -> str:
        """The strict audit and the load of the pack refuse it; the audit lists each of `lines`."""
        report, code = run_audit(self.pack, strict=True)
        self.assertEqual(code, 1, report)
        for line in lines:
            self.assertIn(f"- {line}\n", report + "\n")
        with self.assertRaises(PackZonesError):
            zones_of_pack(self.pack)
        return report

    def accepted(self) -> None:
        report, code = run_audit(self.pack, strict=True)
        self.assertEqual(code, 0, report)
        zones_of_pack(self.pack)


class MemoryDirectoryTests(PackCase):
    def card(self, zone, npc_id, name, tier=None):
        # Filenames must work even on a case-insensitive host and when the id names a Windows device.
        home = self.pack / "zones" / zone
        text = npc_card(npc_id, []).replace(f"name: {npc_id.upper()}", f"name: {name}")
        (home / "npcs" / f"{name}.md").write_text(text, encoding="utf-8")
        if tier:
            (home / "personas").mkdir(exist_ok=True)
            (home / "personas" / f"{name}.md").write_text(
                f"---\npersona_id: p-{name}\nnpc_id: {npc_id}\ntier: {tier}\nversion: v1\nsource: original\n"
                "license: MIT\n---\n\nA traveler.\n", encoding="utf-8")

    def test_reserved_npc_ids_even_without_a_persona(self):
        for npc_id in ("ZoNeS", "con", "Aux", "NUL", "prn", "com1", "LPT9"):
            with self.subTest(npc_id):
                self.write({"a": {"flags": {"x": {}}}})
                self.card("a", npc_id, "Guard")
                self.assertIn("npc_id", self.refused())

    def test_same_zone_ids_differ_in_more_than_case(self):
        self.write({"a": {"flags": {"x": {}}}})
        self.card("a", "npc-guard", "Guard")
        self.card("a", "NPC-GUARD", "Keeper")
        self.assertIn("differ only in case", self.refused())

    def test_across_zones_only_world_memory_shares_a_directory(self):
        for tier in ("COMPANION", "WORLD_UNIQUE", "VENDOR", "AMBIENT"):
            with self.subTest(tier):
                self.write({"a": {"flags": {"x": {}}}, "b": {"flags": {"y": {}}}})
                self.card("a", "npc-guard", "Guard", tier)
                self.card("b", "NPC-GUARD", "Keeper", tier)
                if tier in ("VENDOR", "AMBIENT"):
                    self.accepted()
                else:
                    self.assertIn("differ only in case", self.refused())
                    self.card("b", "npc-guard", "Keeper", tier)  # same NPC, same spelling
                    self.accepted()

    def test_across_zones_one_tier_and_one_home_for_a_vendor(self):
        for a, b in (("VENDOR", "VENDOR"), ("VENDOR", None), (None, "VENDOR"),
                     ("COMPANION", "AMBIENT"), ("WORLD_UNIQUE", None), ("AMBIENT", "AMBIENT")):
            with self.subTest(a=a, b=b):
                self.write({"a": {"flags": {"x": {}}}, "b": {"flags": {"y": {}}}})
                self.card("a", "npc-guard", "Guard", a)
                self.card("b", "npc-guard", "Keeper", b)
                report, code = run_audit(self.pack, strict=True)
                if "VENDOR" in (a, b) or a and b and a != b:
                    self.assertEqual(code, 1, report)
                    self.assertIn("npc-guard", report)
                    self.assertIn("VENDOR" if "VENDOR" in (a, b) else "tier", report)
                    warnings = []
                    zones_of_pack(self.pack, warnings)
                    self.assertEqual(warnings, [])  # the single-player session already reports its own warning
                else:
                    self.assertEqual(code, 0, report)

    def test_a_zone_without_vendors_needs_no_memory_directory(self):
        self.write({"a": {"flags": {"x": {}}}, "b": {"flags": {"y": {}}}})
        env = self.pack / "zones" / "b" / "environment.yaml"
        for zid in ("A", "aux"):
            with self.subTest(zid):
                env.write_text(f'zone_id: "{zid}"\n{ENVIRONMENT}', encoding="utf-8")
                self.accepted()

    def test_audit_ambiguous_zone_ids_without_refusing_old_packs(self):
        self.write({"a": {"flags": {"x": {}}}})
        env = self.pack / "zones" / "a" / "environment.yaml"
        for zid in ("a/b", "a\0b", "a\nb", "a\u202eb", "港口"):
            with self.subTest(zid=zid):
                env.write_text(f"zone_id: {json.dumps(zid)}\n{ENVIRONMENT}", encoding="utf-8")
                self.assertIn(zid, zones_of_pack(self.pack)[0])
                self.assertEqual(audit(self.pack, strict=True, serving=True).code, 0)
                report, code = run_audit(self.pack, strict=True)
                if zid == "港口":
                    self.assertEqual(code, 0, report)
                else:
                    self.assertEqual(code, 1, report)
                    self.assertIn("zones/a: zone_id", report)

    def test_zone_ids_must_not_alias_vendor_directories(self):
        self.write({"a": {"flags": {"x": {}}}, "b": {"flags": {"y": {}}}})
        self.card("a", "npc-guard", "Guard", "VENDOR")
        self.card("b", "npc-keeper", "Keeper", "VENDOR")
        env = self.pack / "zones" / "b" / "environment.yaml"
        for zid in ("AuX", "bad/id", "A"):
            with self.subTest(zid):
                env.write_text(f'zone_id: "{zid}"\n{ENVIRONMENT}', encoding="utf-8")
                self.assertIn("zone_id", self.refused())


# --------------------------------------------------------------------------- both ends of an exclusive pair


class ExclusivePairAcrossZonesTests(PackCase):
    def test_a_flag_whose_own_pair_is_met_two_zones_on_can_never_unlock(self):
        """RFC-0002 §2.5: `zone-a/x` excludes `zone-b/y`, x needs `zone-b/z` and z needs y. x is an end of the pair
        itself: what is looked at is x and its prerequisites, {x, z, y}. z alone is no dead end."""
        self.write({"zone-a": {"flags": {"x": {"requires_flags": ["zone-b/z"], "excludes_flags": ["zone-b/y"]}}},
                    "zone-b": {"flags": {"y": {}, "z": {"requires_flags": ["y"]}}}}, {"y": "zone-b", "z": "zone-b"})
        report = self.refused("zones/zone-a: flag_rules.x: prerequisites include mutually exclusive flags 'x' and "
                              "'zone-b/y' (it can never unlock; the pair is declared in zone 'zone-a')")
        self.assertEqual(report.count("mutually exclusive"), 1, report)

    def test_a_pair_of_two_private_ends_is_found_through_shared_flags(self):
        """The ends need not be flags a zone could name: zone-c needs two shared flags whose own prerequisites, private
        to zone-a, exclude each other."""
        self.write({"zone-a": {"flags": {"left": {"excludes_flags": ["right"]}, "right": {},
                                         "went_left": {"requires_flags": ["left"]},
                                         "went_right": {"requires_flags": ["right"]}}},
                    "zone-c": {"flags": {"both": {"requires_flags": ["zone-a/went_left", "zone-a/went_right"]}}}},
                   {"went_left": "zone-a", "went_right": "zone-a"})
        self.refused("zones/zone-c: flag_rules.both: prerequisites include mutually exclusive flags 'zone-a/left' and "
                     "'zone-a/right' (it can never unlock; the pair is declared in zone 'zone-a')")

    def test_an_npc_and_a_flag_that_needs_the_npc_are_found_too(self):
        self.write({"zone-a": {"flags": {"relic": {}}},
                    "zone-b": {"flags": {"refused": {"excludes_flags": ["zone-a/relic"]},
                                         "after": {"requires_flags": ["refused"]},
                                         "talked": {"npc_present": ["npc-g"], "requires_flags": ["after"]}},
                               "npcs": {"npc-g": ["zone-a/relic"], "npc-h": ["zone-a/relic", "after"]}}},
                   {"relic": "zone-a"})
        # one zone sees all of this pair: its own validation says it, and the pack does not say it again
        report = self.refused(
            "flag_rules.talked: prerequisites include mutually exclusive flags 'refused' and 'zone-a/relic' (it can "
            "never unlock)",
            "npcs/npc-h.md: appears_when needs mutually exclusive flags 'refused' and 'zone-a/relic' (the NPC can "
            "never appear)")
        self.assertNotIn("## ✗ shared flags", report)
        # the same NPC one zone on: only the pack sees it
        self.write({"zone-a": {"flags": {"relic": {}, "shown": {"requires_flags": ["relic"]}}},
                    "zone-b": {"flags": {"refused": {"excludes_flags": ["zone-a/relic"]}},
                               "npcs": {"npc-h": ["zone-a/shown", "refused"]}}},
                   {"relic": "zone-a", "shown": "zone-a"})
        self.refused("zones/zone-b: npcs/npc-h.md: appears_when needs mutually exclusive flags 'refused' and "
                     "'zone-a/relic' (the NPC can never appear; the pair is declared in zone 'zone-b')")

    def test_the_errors_and_the_work_across_zones_are_bounded(self):
        many = {f"k{i:02d}": {"requires_flags": ["zone-a/shown", "refused"]} for i in range(8)}
        self.write({"zone-a": {"flags": {"relic": {}, "shown": {"requires_flags": ["relic"]}}},
                    "zone-b": {"flags": {"refused": {"excludes_flags": ["zone-a/relic"]}, **many}}},
                   {"relic": "zone-a", "shown": "zone-a"})
        from theseed.fs import PackRoot
        from theseed.pack.loader import load_zone_at
        with PackRoot.open(self.pack) as root:
            zones = [load_zone_at(self.pack / "zones" / zid, root) for zid in ("zone-a", "zone-b")]
        self.assertEqual(len(cross_zone_prerequisites(zones)), 8)
        found = cross_zone_prerequisites(zones, ValidationLimits(max_diagnostics=3))
        self.assertEqual(len(found), 4, found)
        self.assertIn("more than 3 cross-file problems", found[-1])
        notes: list[str] = []
        self.assertEqual(cross_zone_validate(zones, ValidationLimits(max_graph_steps=10), notes), [])
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("10 steps", notes[0])
        # what was not looked for is a warning of the audit, and no pass of a strict one: eight errors are there
        report, code = run_audit(self.pack, limits=ValidationLimits(max_graph_steps=65))
        self.assertIn("## ⚠ checks that were not finished\n- warning: the flag-prerequisite analysis needs more than 65 "
                      "steps", report)
        self.assertIn("Note: warnings do not stop a zone from running", report)
        self.assertEqual(code, 0, report)
        report, code = run_audit(self.pack, strict=True, limits=ValidationLimits(max_graph_steps=65))
        self.assertIn("## ✗ checks that were not finished\n- the flag-prerequisite analysis needs more than 65 steps", report)
        self.assertEqual(code, 1, report)
        not_known = "is not known: .*the flag-prerequisite analysis needs more than 65"
        with mock.patch("theseed.world.pack.ValidationLimits", lambda: ValidationLimits(max_graph_steps=65)):
            with self.assertRaisesRegex(PackZonesError, not_known):
                zones_of_pack(self.pack)                         # nor is it played ...
            for warned in (None, []):
                with self.assertRaisesRegex(PackZonesError, "every zone of it must load: .*" + not_known):
                    pack_of_zone(zones[0], warned)
            told, warned, apart = [], [], []                     # ... unless a host hears of it, and goes on by its own word
            zones_of_pack(self.pack, told)
            self.assertTrue(any("needs more than 65 steps" in note for note in told), told)
            zones_of_pack(self.pack, warned, apart)
            self.assertTrue(apart)
            self.assertEqual(sorted({*warned, *apart}), sorted(told))                   # the same, each said once

    def test_unfinished_checks_name_the_zone_directory(self):
        self.write({"zone-a": {"flags": {"x": {}, "y": {"requires_flags": ["x"], "excludes_flags": ["z"]}, "z": {}}}})
        for strict in (False, True):
            report, code = run_audit(self.pack, strict=strict, limits=ValidationLimits(max_graph_steps=7))
            self.assertEqual(code, int(strict))
            self.assertIn("zones/zone-a: ", report.split("checks that were not finished\n", 1)[1], report)

    def test_a_zone_whose_own_checks_were_not_finished_is_no_pass_either(self):
        chain = {f"k{i:02d}": {"requires_flags": [f"k{i - 1:02d}"] if i else []} for i in range(20)}
        self.write({"zone-a": {"flags": {**chain, "other": {"excludes_flags": ["k00"]},
                                         "last": {"requires_flags": ["k19", "other"]}}}})
        self.assertIn("mutually exclusive flags 'k00' and 'other'", run_audit(self.pack, strict=True)[0])
        found = {}
        for steps in range(1, 400):
            for strict in (False, True):
                report, code = run_audit(self.pack, strict=strict, limits=ValidationLimits(max_graph_steps=steps))
                if "were not all looked for" in report:
                    found[strict] = code
                    self.assertIn("## ✗ checks" if strict else "## ⚠ checks", report)
        self.assertEqual(found, {False: 0, True: 1})


    def test_a_story_through_a_hundred_zones_is_looked_at_whole(self):
        """Each zone's chain of 60 flags goes on from the zone before, with a side branch at every fourth step: the
        default budgets reach the end of it, where one flag needs the branch the story did not take in zone-000."""
        ids = [f"zone-{i:03d}" for i in range(100)]
        shared = {f"end{i:03d}": zid for i, zid in enumerate(ids)} | {"side000": ids[0]}
        zones = []
        for i, zid in enumerate(ids):
            chain = [f"f{j}" for j in range(59)] + [f"end{i:03d}"]
            before = [f"{ids[i - 1]}/end{i - 1:03d}"] if i else []
            rules = {flag: {"requires_flags": [chain[j - 1]] if j else before} for j, flag in enumerate(chain)}
            rules |= {f"side{j:03d}": {"excludes_flags": [chain[j]]} for j in range(0, 59, 4)}
            if i == 99:
                rules["last"] = {"requires_flags": ["end099", "zone-000/side000"]}
            zones.append(bare_zone(zid, rules, {}, shared))
        notes: list[str] = []
        self.assertEqual(cross_zone_validate(zones, ValidationLimits(), notes),
                         ["zones/zone-099: flag_rules.last: prerequisites include mutually exclusive flags 'zone-000/f0' "
                          "and 'zone-000/side000' (it can never unlock; the pair is declared in zone 'zone-000')"])
        self.assertEqual(notes, [])


class LoopsAcrossZonesTests(PackCase):
    """The search for loops across zones is bounded as the rest of the analysis is: by `max_diagnostics`, and by the step
    budget it shares with the search for exclusive pairs."""

    def looped(self, count: int, back: int) -> list[Zone]:
        """A chain that goes from zone-a to zone-b and back at every step, each flag of it also needing `back` of the
        first ones: about `count * back` loops across the two zones, and none inside one."""
        ids = ("zone-a", "zone-b")
        nodes = [(ids[i % 2], f"f{i:04d}") for i in range(count)]
        shared = {flag: zid for zid, flag in nodes}
        rules: dict[str, dict] = {zid: {} for zid in ids}
        for i, (zid, flag) in enumerate(nodes):
            needs = [f"{z}/{f}" for z, f in nodes[:2 * back] if z != zid]
            if i + 1 < count:
                needs.append("/".join(nodes[i + 1]))
            rules[zid][flag] = {"requires_flags": list(dict.fromkeys(needs))}
        return [bare_zone(zid, rules[zid], {}, shared) for zid in ids]

    def test_the_loops_listed_and_the_time_they_take_are_bounded(self):
        """By steps, whatever the machine takes for one: all but the listing of loops is linear."""
        zones = self.looped(4000, 8)
        steps, counter = [], analysis._step_counter

        def counting(limits, whose):
            charge = counter(limits, whose)

            def counted(amount: int = 1) -> None:
                steps.append(amount)
                charge(amount)
            return counted
        with mock.patch.object(analysis, "_step_counter", counting), \
                mock.patch.object(analysis._Told, "always", autospec=True, side_effect=analysis._Told.always) as always:
            errors = cross_zone_validate(zones, ValidationLimits())
        self.assertLess(sum(steps), 400_000)
        self.assertLess(always.call_count, 10)                              # (what the quest of all these flags waits for, once a graph)
        self.assertEqual(len(errors), ValidationLimits().max_diagnostics + 1)
        self.assertTrue(all("circular flag prerequisites across zones" in e for e in errors[:-1]))
        self.assertIn("more than 200 cross-file problems", errors[-1])
        self.assertLess(max(map(len, errors)), 1000)

    def test_a_loop_is_written_out_whole(self):
        """RFC-0002 §2.5: every flag of it, for whoever mends it; a bounded validation cuts one that is out of all measure, and
        one without limits never does."""
        ids = [f"zone-{i:03d}" for i in range(60)]
        for size, limits, whole in ((13, ValidationLimits(), True), (39, ValidationLimits(), True), (40, ValidationLimits(), True),
                                    (41, ValidationLimits(), False), (41, None, True), (60, ValidationLimits(), False),
                                    (60, None, True)):
            with self.subTest(size=size, limits=limits is not None):
                shared = {f"end{i:03d}": ids[i] for i in range(size)}
                zones = [bare_zone(ids[i], {f"end{i:03d}": {"requires_flags": [f"{ids[i - 1]}/end{(i - 1) % size:03d}" if i
                                                                                else f"{ids[size - 1]}/end{size - 1:03d}"]}}, {}, shared)
                         for i in range(size)]
                (error,) = cross_zone_validate(zones, limits)
                self.assertEqual(sum(f"/end{i:03d}" in error for i in range(size)) == size, whole, error)
                self.assertEqual("more) …" in error, not whole)

    def test_a_budget_spent_on_loops_is_one_warning_and_ends_both_searches(self):
        zones = self.looped(40, 3)
        notes: list[str] = []
        errors = cross_zone_validate(zones, ValidationLimits(max_graph_steps=300), notes)
        self.assertEqual(len(notes), 1, notes)
        self.assertIn("needs more than 300 steps: this world pack's flag graph is too large", notes[0])
        self.assertIn("the circular and the mutually exclusive prerequisites across zones were not all looked for", notes[0])
        self.assertTrue(all("circular" in e for e in errors), errors)             # what was found before stays found

    def test_loops_inside_a_zone_that_does_not_validate_count_too(self):
        """They are that zone's errors and are not listed again; following them is work all the same."""
        rules = {f"f{i:04d}": {"requires_flags": [f"f{(i + 1) % 3000:04d}", *(f"f{j:04d}" for j in range(8) if j < i)]}
                 for i in range(3000)}
        zones = [bare_zone("zone-a", rules, {}, {"s": "zone-b"}), bare_zone("zone-b", {"s": {}}, {}, {"s": "zone-b"})]
        notes: list[str] = []
        self.assertEqual(cross_zone_validate(zones, ValidationLimits(), notes), [])
        self.assertEqual(len(notes), 1, notes)


class NestedPackTests(PackCase):
    """A world pack inside another one: `seed audit --strict` says so, as `zones_of_pack` refuses it."""

    def nest(self, shared: dict | None, *, zones: bool = True) -> None:
        self.write({"zone-m": {"flags": {"mini": {}}}})
        inner = self.base / "inner"
        shutil.move(self.pack, inner)
        if not zones:
            shutil.rmtree(inner / "zones")
        self.write({"zone-a": {"flags": {"relic": {}}}, "zone-b": {"flags": {"other": {}}}}, shared)
        (self.pack / "examples").mkdir()
        shutil.move(inner, self.pack / "examples" / "mini")

    def test_a_pack_inside_a_pack_is_refused_by_both(self):
        for shared in ({"relic": "zone-a"}, None):
            with self.subTest(shared=bool(shared)):
                self.nest(shared)
                report = self.refused()
                self.assertIn("- the world pack 'pack' holds another world pack at 'examples/mini' (it has a "
                              "world-pack.yaml of its own): keep one world pack outside the directory of another", report)

    def test_a_manifest_without_zones_and_packs_side_by_side_are_no_nested_pack(self):
        self.nest({"relic": "zone-a"}, zones=False)
        self.accepted()
        side = self.base / "side"
        for name, zone in (("one", "zone-a"), ("two", "zone-b")):
            self.write({zone: {"flags": {"relic": {}}}})
            side.mkdir(exist_ok=True)
            shutil.move(self.pack, side / name)
        report, code = run_audit(side, strict=True)
        self.assertEqual(code, 0, report)


class PacksSideBySideTests(PackCase):
    """RFC-0002 §2.5: every check over a whole pack is of one world-pack.yaml's directory; packs side by side below the
    audit root are several worlds, which may state the same zone id."""

    RING = {"a": {"requires_flags": ["b"]}, "b": {}}

    def side_by_side(self, **packs) -> Path:
        """Each of `packs` ({name: (zones, shared)}) written into its own directory below `side`."""
        side = self.base / "side"
        shutil.rmtree(side, ignore_errors=True)
        side.mkdir()
        for name, (zones, shared) in packs.items():
            self.write(zones, shared)
            shutil.move(self.pack, side / name)
        return side

    def test_two_packs_may_state_the_same_zone_id(self):
        zones = {"zone-a": {"flags": {"relic": {}}}, "zone-b": {"flags": {"gate": {"requires_flags": ["zone-a/relic"]}}}}
        side = self.side_by_side(one=(zones, {"relic": "zone-a"}), two=(zones, {"relic": "zone-a"}))
        report, code = run_audit(side, strict=True)
        self.assertEqual(code, 0, report)
        self.assertEqual(report.count("## ✓"), 4)

    def test_a_repeat_inside_one_of_them_is_that_packs(self):
        zones = {"zone-a": {"flags": {"relic": {}}}, "zone-b": {"flags": {"other": {}}}}
        side = self.side_by_side(one=(zones, None), two=(zones, None))
        env = side / "two" / "zones" / "zone-b" / "environment.yaml"
        env.write_text(env.read_text("utf-8").replace('zone_id: "zone-b"', 'zone_id: "zone-a"'), "utf-8")
        report, code = run_audit(side, strict=True)
        self.assertEqual(code, 1)
        self.assertIn("- world pack 'two': zone id 'zone-a' is stated by more than one zone (zones/zone-a, zones/zone-b): "
                      "a zone id is unique in a world pack\n", report + "\n")
        self.assertNotIn("'one'", report)
        alone, _ = run_audit(side / "two", strict=True)       # audited alone, it says what it always said
        self.assertIn("\n- zone id 'zone-a' is stated by more than one zone (zones/zone-a, zones/zone-b): ", alone)

    def test_each_has_its_own_shared_flags_and_length_of_the_day(self):
        def pack(minutes):
            return ({"zone-a": {"flags": {"relic": {}}, "env": cycles(minutes)},
                     "zone-b": {"flags": {"x": {}}, "env": cycles(minutes)}}, {"relic": "zone-a"})
        report, code = run_audit(self.side_by_side(one=pack(240), two=pack(1440)), strict=True)
        self.assertEqual(code, 0, report)

    def test_no_pack_refers_to_a_zone_of_another(self):
        side = self.side_by_side(
            one=({"zone-a": {"flags": {"relic": {}}}}, {"relic": "zone-a"}),
            two=({"zone-c": {"flags": {"gate": {"requires_flags": ["zone-a/relic"]}}}}, {"relic": "zone-a"}))
        report, code = run_audit(side, strict=True)
        self.assertEqual(code, 1)
        self.assertIn("- world pack 'two': shared_flags.relic: owner 'zone-a' is not a zone of this world pack\n",
                      report + "\n")

    def test_the_step_budget_is_one_for_all_of_them(self):
        """What two packs need together, never what each needs: the rest is not looked for, and a warning says so."""
        rules = {"s": {}, **{f"f{i:03d}": {"requires_flags": ["zone-a/s"]} for i in range(100)}}
        pack = ({"zone-a": {"flags": {"s": {}}}, "zone-b": {"flags": {k: v for k, v in rules.items() if k != "s"}}},
                {"s": "zone-a"})
        one, both = self.side_by_side(one=pack), None
        enough = next(n for n in range(100, 5000, 20) if "warning" not in run_audit(one, limits=ValidationLimits(max_graph_steps=n))[0])
        both = self.side_by_side(one=pack, two=pack)
        report, code = run_audit(both, strict=True, limits=ValidationLimits(max_graph_steps=enough))
        self.assertEqual(code, 1, report)                      # what was not looked for passes no strict audit
        self.assertIn("- world pack 'two': the flag-prerequisite analysis needs more than", report)
        self.assertNotIn("world pack 'one'", report)
        report, _ = run_audit(both, limits=ValidationLimits(max_graph_steps=2 * enough))
        self.assertNotIn("warning", report)

    def test_zones_without_a_manifest_beside_a_pack_are_one_group(self):
        side = self.side_by_side(one=({"zone-a": {"flags": {"relic": {}}}}, None),
                                 loose=({"zone-a": {"flags": {"relic": {}}}, "zone-b": {"flags": {"x": {}}}}, None))
        (side / "loose" / "world-pack.yaml").unlink()
        report, _ = run_audit(side)
        self.assertNotIn("zone id 'zone-a' is stated by more than one", report)

    def test_a_pack_inside_one_of_them_is_still_found(self):
        zones = {"zone-a": {"flags": {"relic": {}}}}
        side = self.side_by_side(one=(zones, None), two=(zones, None))
        (side / "one" / "examples").mkdir()
        shutil.copytree(side / "two", side / "one" / "examples" / "mini")
        report, code = run_audit(side, strict=True)
        self.assertEqual(code, 1)
        self.assertIn("- the world pack 'one' holds another world pack at 'examples/mini'", report)
        self.assertEqual(report.count("is stated by more than one"), 0, report)


class WorldFlagOnTheWayTests(PackCase):
    """RFC-0003 §2.5: a pair of player flags excludes for one player; a world flag met on the way may be another
    player's, so what it needs does not count. A pair of world flags counts everything."""

    def gate(self, scope: str) -> dict:
        ends = {"scope": scope}
        return {"x": {**ends, "excludes_flags": ["y"]}, "y": ends,
                "gate": {"scope": "world", "requires_flags": ["x"]}, "z": {"requires_flags": ["gate", "y"]}}

    def test_a_gate_another_player_may_open_is_no_dead_end_for_player_flags(self):
        self.write({"zone-a": {"flags": self.gate("player"), "npcs": {"npc-z": ["gate", "y"]}}})
        self.accepted()
        self.write({"zone-a": {"flags": self.gate("world"), "npcs": {"npc-z": ["gate", "y"]}}})
        self.refused("flag_rules.z: prerequisites include mutually exclusive flags 'x' and 'y' (it can never unlock)",
                     "npcs/npc-z.md: appears_when needs mutually exclusive flags 'x' and 'y' (the NPC can never "
                     "appear)")

    def test_a_world_flag_that_needs_both_player_flags_itself_is_a_dead_end(self):
        """The one who establishes it is one player: its own prerequisites count."""
        self.write({"zone-a": {"flags": {"x": {"excludes_flags": ["y"]}, "y": {}, "met_x": {"requires_flags": ["x"]},
                                         "gate": {"scope": "world", "requires_flags": ["met_x", "y"]}}}})
        report = self.refused("flag_rules.gate: prerequisites include mutually exclusive flags 'x' and 'y' (it can "
                              "never unlock)")
        self.assertEqual(report.count("mutually exclusive"), 1, report)

    def test_the_same_across_zones(self):
        def pack(scope: str) -> None:
            ends = {"scope": scope}
            self.write({"zone-a": {"flags": {"x": {**ends, "excludes_flags": ["zone-b/y"]},
                                             "gate": {"scope": "world", "requires_flags": ["x"]}}},
                        "zone-b": {"flags": {"y": ends, "z": {"requires_flags": ["zone-a/gate", "y"]}}}},
                       {"y": "zone-b", "gate": "zone-a"})
        pack("player")
        self.accepted()
        pack("world")
        self.refused("zones/zone-b: flag_rules.z: prerequisites include mutually exclusive flags 'y' and 'zone-a/x' "
                     "(it can never unlock; the pair is declared in zone 'zone-a')")


# --------------------------------------------------------------------------- one length of the main cycle


def cycles(*minutes: int, extra: int | None = None) -> str:
    """`cycles` whose main cycle has a phase of each of `minutes` (and another cycle of one phase of `extra`)."""
    def phases(names, lengths):
        return "".join(f"      - {{id: {n}, duration_min: {m}, temp_c_range: [10, 20]}}\n" for n, m in zip(names, lengths))
    text = "cycles:\n  - id: day\n    phases:\n" + phases([f"p{i}" for i in range(len(minutes))], minutes)
    return text + (f"  - id: tide\n    phases:\n{phases(['tide'], [extra])}" if extra else "")


class MainCycleLengthTests(PackCase):
    def two(self, env_a: str, env_b: str, *, shared: bool) -> None:
        self.write({"zone-a": {"flags": {"relic": {}}, "env": env_a}, "zone-b": {"flags": {"other": {}}, "env": env_b}},
                   {"relic": "zone-a"} if shared else None)

    LENGTHS = "(240 minutes in 'zone-a'; 1440 minutes in 'zone-b')"

    def test_a_pack_with_shared_flags_needs_one_length(self):
        for env_b in (cycles(1440), ""):                     # stated, or the default day of a zone without `cycles`
            with self.subTest(env_b=bool(env_b)):
                self.two(cycles(100, 140), env_b, shared=True)
                self.assertIn(f"the zones' main cycles are not of one length {self.LENGTHS}", self.refused())

    def test_the_default_day_counts_and_phases_and_other_cycles_may_differ(self):
        self.two("", cycles(700, 740, extra=90), shared=True)
        self.accepted()
        zones, _lock = zones_of_pack(self.pack)
        self.assertEqual({zid: World(zone).cycle_minutes() for zid, zone in zones.items()},
                         {"zone-a": 1440, "zone-b": 1440})      # what a memory's half life is, default or not

    def test_many_zones_are_named_a_few_at_a_time(self):
        self.write({"zone-z": {"flags": {"relic": {}}, "env": cycles(240)},
                    **{f"zone-{i:02d}": {"flags": {"other": {}}} for i in range(9)}}, {"relic": "zone-z"})
        self.assertIn("(240 minutes in 'zone-z'; 1440 minutes in 'zone-00', 'zone-01', 'zone-02', 'zone-03', 'zone-04' "
                      "and 4 more)", self.refused())

    def test_a_shared_world_needs_one_length_whether_or_not_the_pack_shares_flags(self):
        """RFC-0003 §2.2: refused when it is made, opened and imported; the pack may still be played alone."""
        self.two("", "", shared=False)
        alike, lock = zones_of_pack(self.pack)
        saved = self.base / "world"
        SharedWorld.create(alike, saved, memory=False, pack_lock=lock).close()
        before = (saved / "world.json").read_bytes()
        single = self.base / "single"
        with SaveRoot.open(single, create=True) as root:
            game, session = SaveGame(root), Session(World(alike["zone-a"], seed=1), None)
            game.start(session)
            game.write(session, lock)

        self.two(cycles(100, 140), "", shared=False)
        self.accepted()                                      # no shared flags: the pack itself is sound
        zones, _lock = zones_of_pack(self.pack)
        made, imported = self.base / "made", self.base / "imported"
        for name, attempt in (("create", lambda: SharedWorld.create(zones, made, memory=False)),
                              ("open", lambda: SharedWorld.open(zones, saved, memory=False)),
                              ("import", lambda: SharedWorld.import_save(zones, single, imported, player_id="alice",
                                                                         memory=False)),
                              ("the class", lambda: SharedWorld(zones, memory=False))):
            with self.subTest(name), self.assertRaises(SharedWorldError) as caught:
                attempt()
            self.assertIn(self.LENGTHS, str(caught.exception))
        self.assertFalse(made.exists() or imported.exists())
        self.assertEqual((saved / "world.json").read_bytes(), before)


class PackAnalysisOracleTests(unittest.TestCase):
    """What the zones and the pack report together against a plain search of the whole graph, on random packs."""

    ZONES = ("zone-a", "zone-b", "zone-c")

    def generate(self, rng):
        flags = {zid: [f"{zid[-1]}{i}" for i in range(rng.randint(2, 6))] for zid in self.ZONES}
        shared = {f: zid for zid in self.ZONES for f in flags[zid] if rng.random() < 0.6}
        # every flag after those it may need: no loop, which the loop tests look for
        ranks = {f"{zid}/{f}": rng.random() for zid in self.ZONES for f in flags[zid]}
        scope = {node: "world" if rng.random() < 0.4 else "player" for node in ranks}
        rules, npcs = {}, {}
        for zid in self.ZONES:
            seen = [f"{zid}/{f}" for f in flags[zid]] + [f"{z}/{f}" for f, z in shared.items() if z != zid]

            def spelled(node, zid=zid):
                return node.partition("/")[2] if node.startswith(zid + "/") else node
            npcs[zid] = {f"npc-{zid[-1]}{i}": rng.sample(seen, min(len(seen), rng.randint(0, 2))) for i in range(2)}
            for f in flags[zid]:
                node = f"{zid}/{f}"
                rule = {"requires_flags": [spelled(n) for n in rng.sample(seen, min(len(seen), rng.randint(0, 2)))
                                           if ranks[n] < ranks[node]],
                        "npc_present": [i for i, needs in npcs[zid].items()
                                        if rng.random() < 0.2 and all(ranks[n] < ranks[node] for n in needs)]}
                others = [n for n in seen if n != node and scope[n] == scope[node]
                          and spelled(n) not in rule["requires_flags"]]
                rule["excludes_flags"] = [spelled(n) for n in others if rng.random() < 0.12]
                if scope[node] == "world":
                    rule["scope"] = "world"
                rules.setdefault(zid, {})[f] = rule
            npcs[zid] = {i: [spelled(n) for n in needs] for i, needs in npcs[zid].items()}
        return rules, npcs, shared

    def zones(self, rules, npcs, shared):
        return [bare_zone(zid, rules[zid], npcs[zid], shared) for zid in self.ZONES]

    def expected(self, rules, npcs):
        def node(zid, ref):
            return ref if "/" in ref else f"{zid}/{ref}"
        deps, world, pairs = {}, set(), set()
        for zid in self.ZONES:
            for f, r in rules[zid].items():
                deps[f"{zid}/{f}"] = {node(zid, n) for n in r["requires_flags"]} \
                    | {node(zid, n) for i in r["npc_present"] for n in npcs[zid][i]}
                if r.get("scope") == "world":
                    world.add(f"{zid}/{f}")
                pairs |= {frozenset((f"{zid}/{f}", node(zid, n))) for n in r["excludes_flags"]}

        def reach(starts, past_world):
            seen, stack = set(), list(starts)
            while stack:
                d = stack.pop()
                if d not in seen:
                    seen.add(d)
                    if past_world or d not in world:
                        stack.extend(deps[d])
            return seen
        found = set()
        for pair in pairs:
            whole = pair <= world
            found |= {n for n in deps if pair <= reach(deps[n], whole) | {n}}
            found |= {f"{zid}/{i}.md" for zid in self.ZONES for i, needs in npcs[zid].items()
                      if pair <= reach([node(zid, n) for n in needs], whole)}
        return found

    def test_a_pack_is_refused_exactly_when_a_plain_search_finds_a_dead_end(self):
        rng = random.Random(11)
        in_a_zone = across = clean = 0
        for _ in range(1500):
            rules, npcs, shared = self.generate(rng)
            zones = self.zones(rules, npcs, shared)
            for zone in zones:
                cross_validate(zone, ValidationLimits())
                self.assertFalse([e for e in zone.errors if "mutually exclusive" not in e], (rules, npcs, zone.errors))
            expected = self.expected(rules, npcs)
            own = {f"{zid}/" + e.partition(":")[0].removeprefix("flag_rules.").removeprefix("npcs/")
                   for zid, zone in zip(self.ZONES, zones) for e in zone.errors if "never be set" not in e}
            self.assertEqual(bool(own), any(zone.errors for zone in zones))
            self.assertLessEqual(own, expected, (rules, npcs))
            if own:                     # the pack looks at zones that validate only: fix those first
                in_a_zone += 1
                continue
            errors = cross_zone_validate(zones, ValidationLimits())
            found, untold = ({e.partition(":")[0].removeprefix("zones/") + "/"
                              + e.partition(": ")[2].partition(":")[0].removeprefix("flag_rules.").removeprefix("npcs/")
                              for e in errors if ("never be set" in e) is waits} for waits in (False, True))
            self.assertEqual(found, expected, (rules, npcs))
            self.assertFalse(untold & expected)            # said once; and one nothing tells of waits for a quest that never comes
            self.assertTrue(found or not untold, (rules, npcs))
            across += bool(found)
            clean += not found
        self.assertGreater(min(in_a_zone, across, clean), 50, (in_a_zone, across, clean))


def rule_of(quests, flag: str) -> dict:
    return next((quest.rules[flag] for quest in quests if flag in quest.rules), {})


class UntoldFlagTests(unittest.TestCase):
    """A flag without a trigger may be set only once a quest that declares it is told of (`World.rule_ok`): a pack in which that never
    comes is refused, and no other."""

    def quest(self, name: str, flags: dict, *, title: str = "任務", needs=(), text=(), zone: str = "zone-a"):
        """`flags`: those with a rule; `text`: those the quest declares in its text alone."""
        return Quest(Path(f"{name}.md"), {"title": title, "prerequisites": list(needs), "zone_id": zone}, "", [*flags, *text], flags)

    def played(self, zone) -> set[str]:
        """Every flag that comes to hold when whoever may appear is always on stage, in whatever order they are set: with flags that
        exclude each other there is more than one way to go on."""
        world, ever = World(zone), set()
        self.met = set()                          # and everybody who appears
        left, seen = [frozenset()], {frozenset()}
        ordered = any(rule.get("excludes_flags") for quest in zone.quests for rule in quest.rules.values())
        while left:
            world.flags = set(left.pop())
            ever |= world.flags
            self.met |= {n.id for n in speakable(world)}
            new = {f for f in world.settable_flags() if world.rule_ok(f, {n.id for n in speakable(world)})}
            for more in ([{f} for f in new] if ordered else [new] if new else []):
                if (state := frozenset(world.flags | more)) not in seen:
                    seen.add(state)
                    left.append(state)
        return ever

    def zone(self, quests, npcs):
        zone = bare_zone("zone-a", {"spare": {}}, npcs, {})
        zone.quests = quests
        return zone

    def judged(self, zone) -> list[str]:
        cross_validate(zone, ValidationLimits())
        return [e for e in zone.errors if "circular" in e or "never be set" in e or "mutually exclusive" in e]

    def test_a_quest_that_waits_for_itself(self):
        for quests in ([self.quest("q", {"open": {}}, needs=["open"])],
                       [self.quest("q", {}, needs=["open"], text=["open"])],
                       [self.quest("a", {}, needs=["key"], text=["open"]), self.quest("b", {}, needs=["open"], text=["key"])],
                       [self.quest("a", {"open": {}}, needs=["key"]), self.quest("b", {"key": {"requires_flags": ["open"], "trigger": "x"}})]):
            zone = self.zone(quests, {})
            self.assertNotIn("open", self.played(zone))
            self.assertEqual(len(self.judged(zone)), 1, zone.errors)
            self.assertIn("a flag without a trigger also needs", zone.errors[0])

    def test_a_quest_that_names_whom_only_it_brings(self):
        zone = self.zone([self.quest("q", {"lit": {}}, title="與零相遇")], {"npc-zero": ["lit"]})
        zone.npcs[0].name = "零"
        self.assertEqual(len(self.judged(zone)), 1, zone.errors)
        told = self.zone([self.quest("q", {"lit": {"trigger": "點燈"}}, title="與零相遇")], {"npc-zero": ["lit"]})
        told.npcs[0].name = "零"
        self.assertEqual((self.judged(told), self.played(told)), ([], {"lit"}))

    def test_one_of_two_quests_is_enough_and_two_that_never_come_are_not(self):
        wait = [self.quest("a", {}, needs=["key"], text=["open"]), self.quest("k", {"key": {"requires_flags": ["open"], "trigger": "x"}})]
        good = self.zone([*wait, self.quest("b", {}, text=["open"])], {})
        self.assertEqual((self.judged(good), self.played(good)), ([], {"open", "key"}))
        bad = self.zone([*wait, self.quest("b", {}, needs=["lamp"], text=["open"]),
                         self.quest("l", {"lamp": {"requires_flags": ["open"], "trigger": "x"}})], {})
        self.assertEqual(len(self.judged(bad)), 1, bad.errors)
        self.assertIn("flag_rules.open: can never be set", bad.errors[-1])

    def test_it_is_refused_exactly_when_play_never_brings_it_about(self):
        """Of 3,000 zones, half with flags that exclude each other. One thing alone is let through: what shows only when the
        ways a flag comes about in are weighed against what comes after it, or against another's."""
        rng, stuck, clean, let_through = random.Random(5), [0, 0], [0, 0], 0
        for n in range(3000):
            pairs = n % 2
            names = [f"f{i}" for i in range(rng.randint(2, 6))]
            cards = {f"npc-{c}": rng.sample(names, rng.randint(0, 2)) for c in "甲乙"[:rng.randint(0, 2)]}
            quests = []
            for n in range(rng.randint(1, 4)):
                mine = rng.sample(names, rng.randint(1, 2))
                rules = {f: {"requires_flags": rng.sample([x for x in names if x != f], rng.choice((0, 0, 1))),
                             **({"trigger": "x"} if rng.random() < 0.4 else {})} for f in mine if rng.random() < 0.7}
                quests.append(self.quest(f"q{n}", rules, title="任務" + "".join(c for c in "甲乙" if rng.random() < 0.25),
                                         needs=rng.sample(names, rng.choice((0, 0, 1, 2))), text=[f for f in mine if f not in rules]))
            missing = [f for f in names if not any(f in q.flags for q in quests)]
            if missing:
                quests.append(self.quest("rest", {f: {"trigger": "x"} for f in missing}))
            owned: set[str] = set()                         # one rule for a flag: a second is an error of its own
            for quest in quests:
                for flag in list(quest.rules):
                    if flag in owned:
                        del quest.rules[flag]
                    owned.add(flag)
            for quest in quests if pairs else ():
                for flag, rule in quest.rules.items():
                    rule["excludes_flags"] = [x for x in names if x != flag and x not in rule.get("requires_flags", ()) and rng.random() < 0.15]
            zone = self.zone(quests, cards)
            for npc in zone.npcs:
                npc.name = npc.id[-1]
            held, errors = self.played(zone), self.judged(zone)
            whole = held == set(names) and self.met == set(cards)
            if pairs and not errors and not whole:
                ways = [f for f in names if not rule_of(quests, f).get("trigger") and sum(f in q.flags for q in quests) + sum(
                    len(q.rules) - 1 for q in quests if f in q.flags and q.rules) > 1]
                self.assertGreater(len(ways), 0, (cards, [(q.meta, q.flags, q.rules) for q in quests], held))
                let_through += 1
                continue
            self.assertEqual(bool(errors), not whole, (cards, [(q.meta, q.flags, q.rules) for q in quests], errors, held))
            stuck[pairs] += bool(errors)
            clean[pairs] += not errors
        self.assertGreater(min(*stuck, *clean), 150, (stuck, clean))
        self.assertLess(let_through, 10)

    def test_two_ways_that_both_need_what_excludes_itself(self):
        spare = {f: {"trigger": "x", **({"excludes_flags": [e]} if e else {})} for f, e in (("a", "b"), ("b", None), ("c", "d"), ("d", None))}
        quests = [self.quest("spare", spare), self.quest("one", {}, needs=["a", "b"], text=["open"]),
                  self.quest("two", {}, needs=["c", "d"], text=["open"])]
        zone = self.zone(quests, {})
        cross_validate(zone, ValidationLimits())
        self.assertEqual(len(zone.errors), 1, zone.errors)
        self.assertIn("each of them waits for includes mutually exclusive flags", zone.errors[0])
        free = self.zone([*quests, self.quest("three", {}, needs=["a"], text=["open"])], {})
        cross_validate(free, ValidationLimits())
        self.assertEqual(free.errors, [])

    def test_one_way_that_needs_itself_and_another_that_needs_a_pair(self):
        """Neither search finds it by itself: the loop has a way out, and that way out needs what excludes itself."""
        two = {"red": {"trigger": "x", "excludes_flags": ["blue"]}, "blue": {"trigger": "x"}}
        for first in ([self.quest("one", {"open": {}}, needs=["open"])],
                      [self.quest("one", {}, needs=["gate"], text=["open"]), self.quest("gate", {"gate": {"trigger": "x", "requires_flags": ["open"]}})]):
            zone = self.zone([self.quest("colour", two), *first, self.quest("other", {}, needs=["red", "blue"], text=["open"])], {})
            self.assertEqual(self.played(zone) & {"open", "gate"}, set())
            cross_validate(zone, ValidationLimits())
            self.assertEqual(len(zone.errors), 1, zone.errors)
            self.assertIn("flag_rules.open: can never be set", zone.errors[0])
            self.assertIn("mutually exclusive flags, or a flag that needs it first", zone.errors[0])
            free = self.zone([*zone.quests, self.quest("third", {}, needs=["red"], text=["open"])], {})
            cross_validate(free, ValidationLimits())
            self.assertEqual(free.errors, [])

    def test_what_another_player_brought_about_is_no_way_after(self):
        """`g`, a flag of the world, needs `f`, and one way to `f` waits for `g`: whoever comes later finds it done."""
        keys = {"k": {"trigger": "x", "excludes_flags": ["x"]}, "x": {"trigger": "x"}, "g": {"trigger": "x", "scope": "world", "requires_flags": ["f"]},
                "h": {"trigger": "x", "requires_flags": ["f", "x"]}}
        zone = self.zone([self.quest("keys", keys), self.quest("one", {}, needs=["g"], text=["f"]), self.quest("two", {}, needs=["k"], text=["f"])], {})
        cross_validate(zone, ValidationLimits())
        self.assertEqual(zone.errors, [])
        self.assertEqual(cross_zone_validate([zone], ValidationLimits()), [])
        keys["g"].pop("scope")                                   # the player's own: it comes after `f`, and `f` needs `k`
        cross_validate(zone, ValidationLimits())
        self.assertEqual(len(zone.errors), 1, zone.errors)
        self.assertIn("flag_rules.h: prerequisites include mutually exclusive flags 'k' and 'x'", zone.errors[0])

    def test_a_long_story_of_flags_with_two_quests_each_is_looked_at_whole(self):
        """1,300 chapters, each told of by two quests that wait for the one before: well within the steps of a validation."""
        chain = [f"c{i}" for i in range(1300)]
        quests = [self.quest("pair", {"sun": {"trigger": "x", "excludes_flags": ["moon"]}, "moon": {"trigger": "x"}})]
        for i, flag in enumerate(chain):
            for n in range(2):
                quests.append(self.quest(f"q{i}-{n}", {}, needs=[chain[i - 1]] if i else [["sun"], ["moon"]][n], text=[flag]))
        zone = self.zone(quests, {})
        cross_validate(zone, ValidationLimits(max_graph_steps=100_000))
        self.assertEqual((zone.errors, zone.unfinished), ([], []))

    def test_a_quest_that_waits_for_a_pair_of_another_zone(self):
        """Nothing but `prerequisites` names the other zone, and nothing but the quest's text declares the flag."""
        shared = {"sun": "zone-a", "moon": "zone-a"}
        for flags, text in (({}, ["open"]), ({"open": {}}, [])):
            zones = [bare_zone("zone-a", {"sun": {"trigger": "x", "excludes_flags": ["moon"]}, "moon": {"trigger": "x"}}, {}, shared), bare_zone("zone-b", {}, {}, shared)]
            zones[1].quests = [self.quest("q", flags, needs=["zone-a/sun", "zone-a/moon", "走到海邊"], text=text, zone="zone-b")]
            for zone in zones:
                cross_validate(zone, ValidationLimits())
                self.assertEqual(zone.errors, [])
            (error,) = cross_zone_validate(zones, ValidationLimits())
            self.assertIn("zones/zone-b: flag_rules.open: prerequisites include mutually exclusive flags 'zone-a/moon' and 'zone-a/sun'", error)

    def test_what_the_quests_wait_for_counts_among_the_dependencies(self):
        """150 flags of one quest that waits for 150 others: 22,500 edges nobody wrote."""
        others = {f"k{i}": {"trigger": "x"} for i in range(150)}
        for flags, refused in ((150, True), (100, False)):
            zone = self.zone([self.quest("keys", others), self.quest("q", {}, needs=list(others), text=[f"f{i}" for i in range(flags)])], {})
            with mock.patch.object(analysis, "_Prerequisites", side_effect=analysis._Prerequisites) as graph:      # (which holds them all)
                cross_validate(zone, ValidationLimits())
            self.assertEqual((graph.called, [("22500 dependency edges" in e) for e in zone.errors]), (not refused, [True] * refused))

    def test_a_need_that_is_written_twice_is_one(self):
        """101 flags the quest names and its rule asks for as well: 100 flags wait for 101, not for 202."""
        keys = [f"k{i}" for i in range(101)]
        zone = self.zone([self.quest("keys", {k: {"trigger": "x"} for k in keys}),
                          self.quest("q", {"rule": {"requires_flags": keys}}, needs=keys, text=[f"f{i}" for i in range(100)])], {})
        cross_validate(zone, ValidationLimits())
        self.assertEqual((zone.errors, zone.unfinished), ([], []))
        cross_validate(zone, ValidationLimits(max_dependency_edges=10_100))
        self.assertIn("10201 dependency edges", "".join(zone.errors))

    def test_what_is_left_of_the_ways_is_counted_too(self):
        """150 flags that two quests declare: one waits for 150 others, the other for a pair that cannot be. 300 edges, then 22,500."""
        keys = [f"k{i}" for i in range(150)]
        flags = [f"f{i}" for i in range(150)]
        two = {"red": {"trigger": "x", "excludes_flags": ["blue"]}, "blue": {"trigger": "x"}}
        zone = self.zone([self.quest("keys", {**two, **{k: {"trigger": "x"} for k in keys}}), self.quest("one", {}, needs=keys, text=flags),
                          self.quest("two", {}, needs=["red", "blue"], text=flags)], {})
        cross_validate(zone, ValidationLimits())
        self.assertEqual((zone.errors, len(zone.unfinished)), ([], 1))
        self.assertIn("more than 20000 dependency edges once the ways that cannot be are left out", zone.unfinished[0])
        cross_validate(zone, ValidationLimits(max_dependency_edges=22_500))
        self.assertEqual((zone.errors, len(zone.unfinished)), ([], 1))              # (as it was: enough this time)

    def test_ways_that_go_one_after_another_are_seen_in_one_round(self):
        """Every flag comes about by `red`; the other way to each waits for `blue` and the flag before."""
        two = {"red": {"trigger": "x", "excludes_flags": ["blue"]}, "blue": {"trigger": "x"}}
        flags = [f"f{i:03}" for i in range(300)]
        quests = [self.quest("two", two), *(self.quest(f"red-{f}", {}, needs=["red"], text=[f]) for f in flags),
                  *(self.quest(f"blue-{f}", {}, needs=["blue", before], text=[f]) for before, f in zip(flags, flags[1:]))]
        for order in (quests, quests[::-1]):
            zone = self.zone(order, {})
            cross_validate(zone, ValidationLimits(max_graph_steps=60_000))
            self.assertEqual((zone.errors, zone.unfinished), ([], []))

    def test_a_loop_in_one_zone_that_only_the_pack_shows(self):
        """GHOST is of zone-a and waits for zone-b/met; the quest that names it, and declares met, is zone-b's."""
        shared = {"met": "zone-b", "k1": "zone-a", "k2": "zone-a"}
        zones = [bare_zone("zone-a", {"k1": {"trigger": "x", "excludes_flags": ["k2"]}, "k2": {"trigger": "x"}}, {"npc-ghost": ["zone-b/met"]}, shared),
                 bare_zone("zone-b", {}, {}, shared)]
        zones[1].quests = [self.quest("q", {"met": {}}, title="與 NPC-GHOST 相遇", zone="zone-b")]
        for zone in zones:
            cross_validate(zone, ValidationLimits())
            self.assertEqual(zone.errors, [])
        (error,) = cross_zone_validate(zones, ValidationLimits())
        self.assertIn("zone-b/met → zone-b/met", error)
        own = bare_zone("zone-a", {}, {}, {"open": "zone-a"})                    # a flag of its own, by its whole name
        own.quests = [self.quest("q", {"open": {}}, needs=["zone-a/open"])]
        cross_validate(own, ValidationLimits())
        self.assertEqual(len(own.errors), 1, own.errors)

    def test_a_pack_whose_zones_are_played_one_by_one_is_only_warned(self):
        zones = [bare_zone("zone-a", {}, {"npc-ann": ["seen_a"]}, {}), bare_zone("zone-b", {}, {"npc-bob": ["seen_b"]}, {})]
        zones[0].quests = [self.quest("a", {"seen_a": {}}, title="NPC-BOB")]
        zones[1].quests = [self.quest("b", {"seen_b": {}}, title="NPC-ANN")]
        told: list[str] = []
        self.assertEqual(cross_zone_validate(zones, ValidationLimits(), together=told), [])
        self.assertEqual(len(told), 1)
        self.assertIn("in a shared world", told[0])
        self.assertEqual(len(cross_zone_validate(zones, ValidationLimits())), 1)          # a pack that is loaded whole is refused

    def test_over_two_zones_it_is_refused_exactly_when_play_never_brings_it_about(self):
        rng, stuck, clean, let_through = random.Random(9), [0, 0], [0, 0], 0
        ids = ("zone-a", "zone-b")
        for n in range(2500):
            pairs = n % 2
            flags = {zid: [f"{zid[-1]}{i}" for i in range(rng.randint(1, 4))] for zid in ids}
            shared = {f: zid for zid in ids for f in flags[zid] if rng.random() < 0.7} or {flags["zone-a"][0]: "zone-a"}
            names, zones = dict(zip(ids, ("甲乙", "丙丁"))), []
            for zid in ids:
                other = [f"{z}/{f}" for f, z in shared.items() if z != zid]
                whole = [f"{zid}/{f}" for f, z in shared.items() if z == zid]
                mine, pool = flags[zid], flags[zid] + other
                cards = {f"npc-{c}": rng.sample(pool, min(len(pool), rng.randint(0, 2))) for c in names[zid][:rng.randint(0, 2)]}
                quests, owned = [], set()
                for n in range(rng.randint(1, 3)):
                    some = rng.sample(mine, rng.randint(1, min(2, len(mine))))
                    rules = {f: {"requires_flags": rng.sample([x for x in pool if x != f], min(len(pool) - 1, rng.choice((0, 0, 1)))),
                                 **({"trigger": "x"} if rng.random() < 0.4 else {})} for f in some if f not in owned and rng.random() < 0.7}
                    owned |= set(rules)
                    asked = pool + whole
                    quests.append(self.quest(f"q{n}", rules, title="任務" + "".join(c for c in "甲乙丙丁" if rng.random() < 0.15),
                                             needs=rng.sample(asked, min(len(asked), rng.choice((0, 0, 1, 2)))), text=[f for f in some if f not in rules],
                                             zone=zid))
                missing = [f for f in mine if not any(f in q.flags for q in quests)]
                if missing:
                    quests.append(self.quest("rest", {f: {"trigger": "x"} for f in missing}, zone=zid))
                for quest in quests if pairs else ():
                    for flag, rule in quest.rules.items():
                        rule["excludes_flags"] = [x for x in pool if x != flag and x not in rule.get("requires_flags", ()) and rng.random() < 0.12]
                zone = bare_zone(zid, {}, cards, shared)
                zone.quests = quests
                for npc in zone.npcs:
                    npc.name = npc.id[-1]
                zones.append(zone)
            pack = dict(zip(ids, zones))
            worlds = {zid: World(zone) for zid, zone in pack.items()}
            for world in worlds.values():
                world.join_pack(pack)
            ever, met, left, seen = set(), set(), [frozenset()], {frozenset()}
            while left:                                        # every order of play, a flag at a time where any excludes another
                state = left.pop()
                ever |= state
                new = []
                for zid, world in worlds.items():
                    world.flags = {f for z, f in state if z == zid}
                    world.shared_flags = {f"{z}/{f}" for z, f in state if shared.get(f) == z}
                    world.zone_flags = {z: {f for y, f in state if y == z} for z in ids if z != zid}
                    here = {n.id for n in speakable(world)}
                    met |= here
                    new += [(zid, f) for f in world.settable_flags() if world.rule_ok(f, here)]
                for more in ([{one} for one in new] if pairs else [new] if new else []):
                    if (later := state | frozenset(more)) not in seen:
                        seen.add(later)
                        left.append(later)
            whole_play = ever == {(zid, f) for zid in ids for f in flags[zid]} and met == {n.id for zone in zones for n in zone.npcs}
            errors = [e for zone in zones for e in self.judged(zone)]
            self.assertEqual(len(errors), sum(len(zone.errors) for zone in zones), [zone.errors for zone in zones])
            errors += cross_zone_validate(zones, ValidationLimits())
            if pairs and not errors and not whole_play:         # (as in one zone)
                let_through += 1
                continue
            self.assertEqual(bool(errors), not whole_play, ([(z.quests, z.npcs) for z in zones], shared, errors, ever))
            stuck[pairs] += bool(errors)
            clean[pairs] += not errors
        self.assertGreater(min(*stuck, *clean), 100, (stuck, clean))
        self.assertLess(let_through, 10)

    def test_two_zones_that_wait_for_one_another(self):
        shared = {"open": "zone-a", "key": "zone-b"}
        zones = [bare_zone(zid, {}, {}, shared) for zid in ("zone-a", "zone-b")]
        zones[0].quests = [self.quest("a", {"open": {}}, needs=["zone-b/key"])]
        zones[1].quests = [self.quest("b", {}, needs=["zone-a/open"], text=["key"])]
        (error,) = cross_zone_validate(zones, ValidationLimits())
        self.assertIn("circular flag prerequisites across zones", error)
        zones[1].quests.append(self.quest("c", {}, text=["key"]))
        self.assertEqual(cross_zone_validate(zones, ValidationLimits()), [])


if __name__ == "__main__":
    unittest.main()
