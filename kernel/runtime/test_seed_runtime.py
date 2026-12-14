#!/usr/bin/env python3
"""Offline tests for kernel/runtime (no LLM, no network): python kernel/runtime/test_seed_runtime.py"""

import io
import json
import os
import random
import re
import sys
import tempfile
import textwrap
import time
import tracemalloc
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import seed_runtime as S  # noqa: E402

EXAMPLE = HERE / "examples" / "mistweir"
ZONE = EXAMPLE / "zones" / "zone-001"

WP = "display_name: t\nruleset:\n  magic_system: none\n"
ENV = textwrap.dedent("""\
    atmosphere:
      temperature_c: 17
      weather_cycle: [a, b]
    hearing:
      layers: [water]
    touch:
      ground_materials: [stone]
    smell:
      primary_notes: [oil]
    """)


def npc(nid="npc-a", name="A", extra="", persona_extra="", routine="afternoon: 在市場"):
    return ("# NPC\n\n```yaml\n" f"npc_id: {nid}\nname: {name}\n{extra}" "persona:\n  speech_style: 短句\n"
            "  knowledge_scope:\n    knows: [x]\n    does_not_know: [y]\n"
            f"  daily_routine:\n    {routine}\n{persona_extra}" "```\n")


def quest(front, body="\n# q\n"):
    return "---\n" + textwrap.dedent(front) + "---\n" + body


class FakeLLM:
    def __init__(self, objs):
        self.objs, self.calls = list(objs), []

    def chat_json(self, messages, schema, name, temperature=None):
        self.calls.append((name, schema, messages))
        return self.objs.pop(0)


class TempPack:
    def __init__(self, files, base=True):
        self.files = ({"world-pack.yaml": WP, "z/environment.yaml": ENV} if base else {}) | files

    def __enter__(self):
        self.dir = tempfile.TemporaryDirectory()
        root = Path(self.dir.name)
        for rel, text in self.files.items():
            if text is None:
                continue
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        return root

    def __exit__(self, *exc):
        self.dir.cleanup()


def errors(files, base=True):
    with TempPack(files, base) as root:
        return S.load_zone(root / "z", root).errors


def world(minute=0):
    return S.World(S.load_zone(ZONE, EXAMPLE), start_minute=minute)


def make_world(files):
    """Context manager-less helper: returns (TempPack, World)."""
    tp = TempPack(files)
    root = tp.__enter__()
    z = S.load_zone(root / "z", root)
    assert not z.errors, z.errors
    return tp, S.World(z)


class ExampleTests(unittest.TestCase):
    def test_example_is_valid(self):
        z = S.load_zone(ZONE, EXAMPLE)
        self.assertEqual(z.errors, [])
        self.assertEqual(z.magic_system, "none")
        self.assertEqual({n.name for n in z.npcs}, {"艾德溫", "小芮"})

    def test_audit_example_strict(self):
        report, code = S.run_audit(EXAMPLE, strict=True)
        self.assertEqual(code, 0, report)
        self.assertIn("✓ zones/zone-001", report)


class StrictFormatTests(unittest.TestCase):
    def assertRejected(self, files, needle, base=True):
        errs = errors(files, base)
        self.assertTrue(any(needle in e for e in errs), f"{needle!r} not in {errs}")

    def test_npc_card_shapes(self):
        self.assertRejected({"z/npcs/a.md": "---\nx: 1\n---\n" + npc()}, "no frontmatter")
        self.assertRejected({"z/npcs/a.md": npc() + "\n```yaml\nappears_when: {requires_flags: [f]}\n```\n"}, "exactly one")
        self.assertRejected({"z/npcs/a.md": npc() + "\n```yaml\nappears_when: {}\n"}, "exactly one")
        self.assertRejected({"z/npcs/a.md": npc().replace("```yaml", "``` yaml")}, "exactly one")
        self.assertRejected({"z/npcs/a.md": "```yaml\n- npc_id: a\n```\n"}, "must be a mapping")
        self.assertRejected({"z/npcs/a.md": npc(extra="mood: happy\n")}, "unknown key")
        self.assertRejected({"z/npcs/a.md": npc(persona_extra="  appears_when: {requires_flags: []}\n")}, "unknown key")
        self.assertRejected({"z/npcs/a.md": npc(extra="aliases: Edwin\n")}, "aliases")
        self.assertRejected({"z/npcs/a.md": npc(extra="appears_when: {requires_flag: [f]}\n")}, "appears_when")
        self.assertRejected({"z/npcs/a.md": npc(extra="appears_when: null\n")}, "appears_when")
        self.assertRejected({"z/npcs/a.md": npc().replace("    does_not_know: [y]\n", "")}, "does_not_know")
        self.assertRejected({"z/npcs/a.md": npc(routine="midnight: 睡")}, "not phases")
        self.assertRejected({"z/npcs/a.md": npc(routine="noon: null")}, "daily_routine")

    def test_identity_namespace(self):
        self.assertRejected({"z/npcs/a.md": npc("Ash", "Alex"), "z/npcs/b.md": npc("npc-b", "Ash")}, "identity 'Ash'")
        self.assertRejected({"z/npcs/a.md": npc("a", "A"), "z/npcs/b.md": npc("b", "B", extra="aliases: [A]\n")}, "identity 'A'")

    def test_quest_shapes(self):
        self.assertRejected({"z/quests/q.md": "# q\nworld_flag.x = true\n"}, "need frontmatter")
        self.assertRejected({"z/quests/q.md": "---\nflag_rules: {x: {}}\n# q\n"}, "not terminated")
        self.assertRejected({"z/quests/q.md": quest("flag_rules:\n  - prize: {}\n")}, "flag_rules must be a mapping")
        self.assertRejected({"z/quests/q.md": quest("flag_rules: null\n")}, "flag_rules must be a mapping")
        self.assertRejected({"z/quests/q.md": quest("flag_rules:\n  p: {requires_flag: [x]}\n")}, "unknown key")
        self.assertRejected({"z/quests/q.md": quest("flag_rules:\n  p: {requires_flags: [nope]}\n")}, "not declared")
        self.assertRejected({"z/quests/q.md": quest("flag_rules:\n  p: {phases: [never]}\n")}, "not a phase")
        self.assertRejected({"z/quests/q.md": quest("flag_rules:\n  p: {npc_present: [ghost]}\n")}, "not an NPC")
        self.assertRejected({"z/quests/q.md": quest("title: t\n")}, "declares no world flags")
        self.assertRejected({"z/quests/q.md": quest("world_flags_set: [x]\n")}, "unknown key")
        self.assertRejected({"z/quests/q.md": quest("flag_rules:\n  p: {}\n  p: {}\n")}, "duplicate key")
        self.assertRejected({"z/quests/a.md": quest("flag_rules:\n  p: {}\n"),
                             "z/quests/b.md": quest("flag_rules:\n  p: {}\n")}, "defined in both")

    def test_environment_shapes(self):
        self.assertRejected({"z/environment.yaml": ENV.replace("temperature_c: 17", "temperature_c: warm")}, "temperature_c")
        self.assertRejected({"z/environment.yaml": ENV.replace("[a, b]", "[' ']")}, "weather_cycle")
        self.assertRejected({"z/environment.yaml": ENV.replace("[a, b]", "clear")}, "weather_cycle")
        self.assertRejected({"z/environment.yaml": ENV.replace("layers: [water]", "layers: []")}, "hearing.layers")
        self.assertRejected({"z/environment.yaml": ENV + "lighting: {day: []}\n"}, "unknown key")
        bad_cycle = ENV + "cycles:\n  - id: c\n    phases:\n      - {id: night, duration_min: 20, temp_c_range: [1, 2]}\n" \
                          "      - {id: morning, duration_min: 0.5, temp_c_range: [1, 2]}\n"
        self.assertRejected({"z/environment.yaml": bad_cycle}, "positive integer")
        self.assertRejected({"z/environment.yaml": ENV + "cycles:\n  - id: c\n    phases:\n      - {id: a, duration_min: 5}\n"},
                            "temp_c_range")
        self.assertRejected({"z/environment.yaml": ENV + "cycles:\n  - id: c\n    phases:\n      - {id: a, duration_min: 5, temp_c_range: [1, 2]}\n      -\n"},
                            "must be a mapping")
        self.assertRejected({"z/environment.yaml": None, "z/README.md": "# z\n"}, "environment.yaml")

    def test_manifest_shapes(self):
        self.assertRejected({"world-pack.yaml": None}, "not found")
        self.assertRejected({"world-pack.yaml": "ruleset: [none]\n"}, "ruleset: must be a mapping")
        for v in ("null", "non", "[none]", "{}"):
            self.assertRejected({"world-pack.yaml": f"ruleset:\n  magic_system: {v}\n"}, "magic_system")
        self.assertRejected({"world-pack.yaml": "ruleset:\n  magic_system: none\n  magic_system: elemental\n"}, "duplicate")

    def test_bom_and_timestamps(self):
        self.assertEqual(errors({"z/quests/q.md": "﻿" + quest("flag_rules:\n  p: {}\nquest_id: 2026-02-29\n")}), [])

    def test_empty_frontmatter_then_rule(self):
        self.assertEqual(errors({"z/quests/q.md": "---\n---\nworld_flag.ok = true\n\n---\n\nmore\n"}), [])

    def test_invalid_zone_refuses_to_run(self):
        with TempPack({"world-pack.yaml": "ruleset: [x]\n"}) as root:
            z = S.load_zone(root / "z", root)
            with self.assertRaises(ValueError):
                S.World(z)
            with redirect_stderr(io.StringIO()):
                self.assertEqual(S.main(["--zone", str(root / "z"), "--pack-root", str(root), "--dry-run"]), 2)


class BoundaryTests(unittest.TestCase):
    def test_symlinked_zone_and_ancestor_rejected(self):
        with TempPack({"pack/world-pack.yaml": WP, "out/world-pack.yaml": WP, "out/z/environment.yaml": ENV,
                       "else/game/world-pack.yaml": WP, "else/game/z/environment.yaml": ENV}, base=False) as root:
            os.symlink(root / "out/z", root / "pack/z")
            os.symlink(root / "else", root / "pack/sub")
            for target in (root / "pack/z", root / "pack/sub/game/z"):
                with self.assertRaises(SystemExit):
                    S.load_zone(target, root / "pack")

    def test_default_boundary_is_cwd(self):
        with TempPack({"pack/world-pack.yaml": WP, "pack/z/environment.yaml": ENV, "other/z/environment.yaml": ENV},
                      base=False) as root:
            with mock.patch("os.getcwd", return_value=str(root / "pack")):
                S.load_zone(root / "pack/z")
                with self.assertRaises(SystemExit):
                    S.load_zone(root / "other/z")

    def test_symlinked_file_refused(self):
        with TempPack({"secret.md": "x"}) as root:
            (root / "z/npcs").mkdir()
            os.symlink(root / "secret.md", root / "z/npcs/leak.md")
            self.assertTrue(any("symlinks are refused" in e for e in S.load_zone(root / "z", root).errors))


class WorldTests(unittest.TestCase):
    def test_clock_and_temperature(self):
        w = world()
        self.assertEqual((w.phase()[0].id, w.temperature()), ("morning_mist", 12.0))
        w.advance(20)
        self.assertEqual(w.phase()[0].id, "clear_day")

    def test_default_day_without_cycles(self):
        tp, w = make_world({})
        try:
            self.assertEqual(w.cycle_source, "default-24h")
            self.assertEqual(w.phase()[0].id, "morning")
        finally:
            tp.__exit__()

    def test_weather_deterministic(self):
        seq = [S.weather_for_slot(["a", "b"], 7, i) for i in range(30)]
        self.assertEqual(seq, [S.weather_for_slot(["a", "b"], 7, i) for i in range(30)])
        self.assertEqual(set(seq), {"a", "b"})

    def test_appears_when_gate(self):
        w = world()
        self.assertEqual([n.name for n in S.speakable(w)], ["艾德溫"])
        w.flags.add("mw_shallows_relit")
        self.assertEqual({n.name for n in S.speakable(w)}, {"艾德溫", "小芮"})

    def test_flag_rules(self):
        w = world(0)
        self.assertEqual(w.settable_flags(), set())
        w.advance(20)
        self.assertEqual(w.settable_flags(), {"mw_shallows_relit"})
        self.assertEqual(w.commit_flags(["mw_shallows_relit"], cast=set())[0], ["mw_shallows_relit"])
        self.assertEqual(w.settable_flags(), set())
        w.advance(50)
        self.assertEqual(w.settable_flags(), {"mw_beast_driven_off", "mw_beast_slain"})
        acc, rej = w.commit_flags(["mw_beast_slain", "mw_beast_driven_off", "mw_shallows_relit"], cast=set())
        self.assertEqual((acc, len(rej)), (["mw_beast_slain"], 2))
        self.assertNotIn("mw_beast_driven_off", w.settable_flags())

    def test_excludes_are_pairwise(self):
        q = quest("flag_rules:\n  alpha: {excludes_flags: [bravo, charlie]}\n  bravo: {}\n  charlie: {}\n")
        tp, w = make_world({"z/quests/q.md": q})
        try:
            w.commit_flags(["bravo"], cast=set())
            self.assertIn("charlie", w.settable_flags())
            self.assertNotIn("alpha", w.settable_flags())
        finally:
            tp.__exit__()

    def test_npc_present_needs_cast_and_commit_needs_cast(self):
        tp, w = make_world({"z/npcs/a.md": npc(), "z/quests/q.md": quest("flag_rules:\n  met: {npc_present: [npc-a]}\n")})
        try:
            self.assertEqual(w.check_flags(["met"], cast=set())[0], [])
            self.assertEqual(w.check_flags(["met"], cast={"npc-a"})[0], ["met"])
            with self.assertRaises(TypeError):
                w.commit_flags(["met"])
        finally:
            tp.__exit__()

    def test_large_cast_quests_are_expressible(self):
        files = {f"z/npcs/{c}.md": npc(f"npc-{c}", c.upper()) for c in "abcd"}
        files["z/quests/q.md"] = quest("flag_rules:\n  council: {npc_present: [npc-a, npc-b, npc-c, npc-d]}\n")
        tp, w = make_world(files)
        try:
            self.assertEqual(S.plan_schema(w)["properties"]["on_stage"]["maxItems"], 4)
            self.assertGreaterEqual(S.turn_schema(w, [n.name for n in S.speakable(w)])["properties"]["dialogue"]["maxItems"], 4)
        finally:
            tp.__exit__()

    def test_aliases_and_schema(self):
        w = world(20)
        self.assertEqual(S.canonical_speaker(w, "燈守").name, "艾德溫")
        names = [n.name for n in S.speakable(w)]
        self.assertEqual(S.turn_schema(w, names)["properties"]["dialogue"]["items"]["properties"]["speaker"]["enum"], ["艾德溫"])
        self.assertNotIn("set_flags", S.turn_schema(w, names)["properties"])
        self.assertEqual(S.plan_schema(w)["properties"]["set_flags"]["items"]["enum"], ["mw_shallows_relit"])

    def test_triggers_and_places_reach_model(self):
        msg = S.build_turn_message(world(20), "我去燈守塔", False)
        self.assertIn("玩家帶燈油到蘆葦淺灘", msg)
        self.assertIn("堰堤東端的三層石塔", msg)

    def test_routine(self):
        w = world(56)
        warden = next(n for n in w.npcs if n.id == "npc-mw-lamp-warden")
        self.assertIn("點大燈籠", S.routine_now(warden, w.active_phases()))


class MagicTests(unittest.TestCase):
    def test_affirmatives(self):
        for bad in ("你舉起手施放火球", "你不慌不忙地施放火球。", "沒有風，你施放火球。", "無數火球從天而降。",
                    "你毫無預兆施法。", "他無聲施法。", "He casts magic without warning.", "You cast a fireball. Then"):
            self.assertTrue(S.magic_violations(bad), bad)

    def test_negations_and_attempts(self):
        for ok in ("這裡沒有任何魔法，也沒有火球術", "你試圖施法，什麼都沒發生。", "You fight without magic.", "他沒有施放火球。"):
            self.assertFalse(S.magic_violations(ok), ok)


PLAN = {"player_intent": "x", "beat": "y", "progress": "推進劇情", "on_stage": [], "set_flags": []}
NO_CAST = {"narration": "風很冷。", "present": [], "dialogue": [], "choices": ["a", "b"]}


class SessionTests(unittest.TestCase):
    def test_plan_then_write_then_commit(self):
        w = world(20)
        llm = FakeLLM([{**PLAN, "on_stage": ["艾德溫"], "set_flags": ["mw_shallows_relit"]},
                       {"narration": "燈油味混著河泥。", "present": ["艾德溫"],
                        "dialogue": [{"speaker": "艾德溫", "line": "油夠點三盞。"}],
                        "choices": ["去淺灘", "set_flags", "問水獸"]}])
        s = S.Session(w, llm)
        out = s.act("我帶燈油去淺灘點燈")
        self.assertEqual([c[0] for c in llm.calls], ["turn_plan", "turn"])
        self.assertEqual(llm.calls[1][1]["properties"]["present"]["items"]["enum"], ["艾德溫"])  # approved cast only
        self.assertIn("艾德溫：「油夠點三盞。」", out)
        self.assertEqual(out.split("你可以：")[1].split("\n")[0], "去淺灘／問水獸")
        self.assertIn("mw_shallows_relit", w.flags)
        self.assertEqual((w.minute, s.last_plan["on_stage"]), (25, ["艾德溫"]))

    def test_rejected_plan_discards_without_retry(self):
        tp, w = make_world({"z/npcs/a.md": npc(), "z/quests/q.md": quest("flag_rules:\n  met: {npc_present: [npc-a]}\n")})
        try:
            bad = {**PLAN, "beat": "她出現了", "set_flags": ["met"]}
            llm = FakeLLM([bad, PLAN, NO_CAST])
            out = S.Session(w, llm).act("x")
            self.assertTrue(out.startswith(S.DISCARDED_TURN))
            self.assertIn("守門拒絕規劃", out)
            self.assertEqual([c[0] for c in llm.calls], ["turn_plan"])   # no re-plan, writer never called
            self.assertFalse(S.valid_plan({**PLAN, "on_stage": ["A", "A"]}, S.plan_schema(w)))
            fmt = FakeLLM([{**PLAN, "beat": 1}, {**PLAN, "beat": "風吹過"}, NO_CAST])  # unrelated format errors are retried
            self.assertIn("風很冷", S.Session(w, fmt).act("x"))
        finally:
            tp.__exit__()

    def test_staged_npc_must_be_present_in_scene(self):
        tp, w = make_world({"z/npcs/a.md": npc(), "z/quests/q.md": quest("flag_rules:\n  met: {npc_present: [npc-a]}\n")})
        try:
            plan = {**PLAN, "on_stage": ["A"], "set_flags": ["met"]}
            empty = {"narration": "塔下空無一人。", "present": [], "dialogue": [], "choices": ["a", "b"]}
            s = S.Session(w, FakeLLM([plan, empty, {**empty, "narration": "還是沒人。"}]))
            self.assertTrue(s.act("x").startswith(S.DISCARDED_TURN))
            self.assertEqual((w.flags, s.last_plan), (set(), None))
            silent = {"narration": "A 在一旁點頭。", "present": ["A"], "dialogue": [], "choices": ["a", "b"]}
            self.assertIn("✅", S.Session(w, FakeLLM([plan, silent])).act("x"))
        finally:
            tp.__exit__()

    def test_writer_output_checked_locally(self):
        w = world(20)
        plan = {**PLAN, "on_stage": ["艾德溫"]}
        missing = {"narration": "n。", "choices": ["a", "b"]}                                   # no present/dialogue
        extra = {"narration": "n。", "present": [], "dialogue": [], "choices": ["a", "b"], "mood": "x"}
        flags = {"narration": "n。", "present": [], "dialogue": [], "choices": ["a", "b"], "set_flags": ["mw_shallows_relit"]}
        for bad in (missing, extra, flags):
            self.assertTrue(S.Session(w, FakeLLM([plan, bad, bad])).act("x").startswith(S.DISCARDED_TURN), bad)
        speaker_not_present = {"narration": "n。", "present": [], "dialogue": [{"speaker": "艾德溫", "line": "嗯"}],
                               "choices": ["a", "b"]}
        self.assertTrue(S.Session(w, FakeLLM([plan, speaker_not_present, speaker_not_present])).act("x")
                        .startswith(S.DISCARDED_TURN))
        self.assertEqual(w.minute, 20)

    def test_failed_rewrite_and_empty_turn_discard(self):
        w = world(20)
        magic = {**NO_CAST, "narration": "你施放火球術。"}
        s = S.Session(w, FakeLLM([{**PLAN, "set_flags": ["mw_shallows_relit"]}, magic, magic]))
        self.assertTrue(s.act("攻擊").startswith(S.DISCARDED_TURN))
        self.assertEqual((w.flags, w.minute, s.history, s.last_plan), (set(), 20, [], None))
        empty = {**NO_CAST, "narration": " ", "choices": ["set_flags", "speaker"]}
        self.assertTrue(S.Session(w, FakeLLM([PLAN, empty, empty])).act("x").startswith(S.DISCARDED_TURN))

    def test_decode_and_transport_errors(self):
        class Broken:
            def __init__(self, exc):
                self.exc, self.n = exc, 0

            def chat_json(self, *a, **k):
                self.n += 1
                raise self.exc
        w = world(20)
        http429 = urllib.error.HTTPError("http://x", 429, "Too Many Requests", {}, io.BytesIO(b""))
        self.addCleanup(http429.close)
        for exc in (ValueError("bad json"), TimeoutError("timed out"), http429, urllib.error.URLError("refused")):
            b = Broken(exc)
            out = S.Session(w, b).act("x")
            self.assertTrue(out.startswith(S.DISCARDED_TURN), exc)
            self.assertEqual((b.n, w.minute, w.flags), (2, 20, set()))
        self.assertFalse(S.valid_plan({}, S.plan_schema(w)))
        self.assertFalse(S.valid_plan({**PLAN, "progress": []}, S.plan_schema(w)))

    def test_no_plan_mode(self):
        tp, w = make_world({"z/npcs/a.md": npc(), "z/quests/q.md": quest("flag_rules:\n  met: {npc_present: [npc-a]}\n")})
        try:
            r = {"narration": "她來了。", "present": [], "dialogue": [], "choices": ["a", "b"], "set_flags": ["met"]}
            self.assertTrue(S.Session(w, FakeLLM([r, r]), plan=False).act("x").startswith(S.DISCARDED_TURN))
            self.assertTrue(S.Session(w, FakeLLM([r, {**r, "set_flags": []}]), plan=False).act("x").startswith(S.DISCARDED_TURN))
            silent = {"narration": "A 在一旁。", "present": ["A"], "dialogue": [], "choices": ["a", "b"], "set_flags": ["met"]}
            self.assertIn("✅", S.Session(w, FakeLLM([silent]), plan=False).act("x"))
        finally:
            tp.__exit__()

    def test_quote_only_line_dropped_and_gated_speaker_rejected(self):
        w = world(20)
        ok = {"narration": "n。", "present": ["艾德溫"], "dialogue": [{"speaker": "艾德溫", "line": "「」"}],
              "choices": ["a", "b"], "set_flags": []}
        out = S.Session(w, FakeLLM([ok]), plan=False).act("x")
        self.assertFalse(out.startswith(S.DISCARDED_TURN))
        self.assertNotIn("艾德溫：", out)
        gated = {"narration": "n。", "present": ["小芮"], "dialogue": [{"speaker": "小芮", "line": "插話"}],
                 "choices": ["a", "b"], "set_flags": []}
        self.assertTrue(S.Session(w, FakeLLM([gated, gated]), plan=False).act("x").startswith(S.DISCARDED_TURN))

    def test_magic_allowed_world(self):
        tp = TempPack({"world-pack.yaml": "ruleset:\n  magic_system: elemental\n"})
        root = tp.__enter__()
        try:
            w = S.World(S.load_zone(root / "z", root))
            llm = FakeLLM([{**NO_CAST, "narration": "你施放火球術。", "set_flags": []}])
            self.assertIn("火球", S.Session(w, llm, plan=False).act("x"))
        finally:
            tp.__exit__()

    def test_misc(self):
        s = S.Session(world(), None, history_turns=0)
        s.history = [{"role": "user", "content": "o"}, {"role": "assistant", "content": "o"}]
        self.assertEqual(len(s.messages_for("x")), 2)
        self.assertIn("用法", S.handle_command(s, "/wait abc"))
        self.assertEqual(s.world.minute, 0)


class TemplateAndTypeTests(unittest.TestCase):
    TPL = HERE.parents[1] / "templates"

    @unittest.skipUnless((HERE.parents[1] / "templates" / "npc-persona.md").exists(), "run inside the-seed")
    def test_shipped_templates_form_a_valid_zone(self):
        files = {"world-pack.yaml": (self.TPL / "world-pack.yaml").read_text(encoding="utf-8"),
                 "z/README.md": (self.TPL / "zone-README.md").read_text(encoding="utf-8"),
                 "z/environment.yaml": (self.TPL / "environment.yaml").read_text(encoding="utf-8"),
                 "z/npcs/npc.md": (self.TPL / "npc-persona.md").read_text(encoding="utf-8"),
                 "z/quests/q.md": (self.TPL / "quest.md").read_text(encoding="utf-8")}
        self.assertEqual(errors(files, base=False), [])

    def test_template_field_types(self):
        cases = [({"z/environment.yaml": ENV.replace("temperature_c: 17", "temperature_c: 17\n  humdity_pct: 5")}, "unknown key"),
                 ({"z/environment.yaml": ENV.replace("temperature_c: 17", "temperature_c: 17\n  humidity_pct: [5]")}, "humidity_pct"),
                 ({"z/npcs/a.md": npc(extra="is_ai_npc: [true]\n")}, "is_ai_npc"),
                 ({"z/quests/q.md": quest("repeatable: 'no'\nflag_rules: {p: {}}\n")}, "repeatable"),
                 ({"z/quests/q.md": quest("type: epic\nflag_rules: {p: {}}\n")}, "type"),
                 ({"z/README.md": "---\ntier: [1]\n---\n"}, "tier"),
                 ({"z/README.md": "---\nai_assisted: true\n---\n"}, "unknown key"),
                 ({"world-pack.yaml": WP + "topology:\n  total_zones: many\n"}, "total_zones")]
        for files, needle in cases:
            errs = errors(files)
            self.assertTrue(any(needle in e for e in errs), (needle, errs))

    def test_cross_file_rules(self):
        self.assertEqual(errors({"z/quests/a.md": quest("flag_rules:\n  p: {}\n"),
                                 "z/quests/b.md": quest("title: b\n", "\nworld_flag.p = true\n")}), [])
        two_cycles = ENV + ("cycles:\n  - id: a\n    phases:\n      - {id: dusk, duration_min: 5, temp_c_range: [1, 2]}\n"
                            "  - id: b\n    phases:\n      - {id: dusk, duration_min: 9, temp_c_range: [1, 2]}\n")
        self.assertTrue(any("zone-wide" in e for e in errors({"z/environment.yaml": two_cycles})))

    def test_weather_optional(self):
        tp, w = make_world({"z/environment.yaml": ENV.replace("  weather_cycle: [a, b]\n", "")})
        try:
            self.assertIsNone(w.weather())
            self.assertNotIn("天氣", S.scene_state(w))
        finally:
            tp.__exit__()

    def test_encoding_and_dangling_links(self):
        with TempPack({}) as root:
            (root / "z/npcs").mkdir()
            (root / "z/npcs/a.md").write_bytes("caf\xe9".encode("latin-1"))
            os.symlink(root / "missing.md", root / "z/README.md")
            errs = S.load_zone(root / "z", root).errors
            self.assertTrue(any("UTF-8" in e for e in errs))
            self.assertTrue(any("README.md" in e and "symlink" in e for e in errs))
            self.assertEqual(S.run_audit(root, strict=True)[1], 1)


class NetworkTests(unittest.TestCase):
    def test_api_key_only_from_seed_variable(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "vendor"}, clear=True):
            self.assertIsNone(S.resolve_api_key())
        with mock.patch.dict(os.environ, {"SEED_LLM_API_KEY": "k"}, clear=True):
            self.assertEqual(S.resolve_api_key(), "k")

    def test_redirects_refused_and_url_validated(self):
        req = urllib.request.Request("http://127.0.0.1:1/v1/chat/completions", headers={"Authorization": "Bearer x"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            S._NoRedirect().redirect_request(req, io.BytesIO(), 302, "Found", {}, "http://elsewhere.example/")
        cm.exception.close()
        with self.assertRaises(ValueError):
            S.LLM("file:///etc/passwd", "m")

    def test_ambient_proxy_ignored(self):
        with mock.patch.dict(os.environ, {"http_proxy": "http://evil:8080", "HTTPS_PROXY": "http://evil:8080"}):
            llm = S.LLM("http://127.0.0.1:9/v1", "m")
            proxies = [h for h in llm.opener.handlers if isinstance(h, urllib.request.ProxyHandler)]
            self.assertFalse([h for h in proxies if h.proxies])  # no handler routes through a proxy

    def test_malformed_envelopes(self):
        llm = S.LLM("http://127.0.0.1:9/v1", "m")

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.close()

        for payload in (b'{"choices":[{"message":null}]}', b'{"choices":[]}', b'[]', b'{"choices":[{"message":{"content":5}}]}'):
            with mock.patch.object(llm.opener, "open", return_value=Resp(payload)):
                with self.assertRaises(ValueError):
                    llm.chat_json([], {}, "t")


class AuditTests(unittest.TestCase):
    def test_missing_root_and_failures(self):
        self.assertEqual(S.run_audit(HERE / "nope")[1], 2)
        with TempPack({"z/npcs/a.md": "broken"}) as root:
            report, code = S.run_audit(root, strict=True)
            self.assertEqual(code, 1)
            self.assertIn("✗ z", report)
        with TempPack({}, base=False) as root:
            self.assertEqual(S.run_audit(root, strict=True)[1], 1)

    def test_cli(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(S.main(["--audit", str(EXAMPLE), "--strict"]), 0)
            self.assertEqual(S.main(["--zone", str(ZONE), "--pack-root", str(EXAMPLE), "--dry-run"]), 0)


class ParsingEdgeCasesTests(unittest.TestCase):
    def test_prompt_following_empty_fields_accepted(self):
        w = world(0)  # nothing settable at minute 0
        plan = {**PLAN, "on_stage": [], "set_flags": []}
        self.assertTrue(S.valid_plan(plan, S.plan_schema(w)))
        out = S.Session(w, FakeLLM([plan, NO_CAST])).act("x")
        self.assertIn("風很冷", out)
        self.assertIn("present：", S.SYSTEM_RULES)

    def test_aliases_normalized_before_validation(self):
        w = world(20)
        llm = FakeLLM([{**PLAN, "on_stage": ["燈守"]},
                       {"narration": "n。", "present": ["Edwin"], "dialogue": [{"speaker": "燈守", "line": "嗯"}],
                        "choices": ["a", "b"]}])
        out = S.Session(w, llm).act("x")
        self.assertIn("艾德溫：「嗯」", out)

    def test_circular_prerequisites_reported(self):
        gated = npc("npc-g", "G", extra="appears_when: {requires_flags: [relit]}\n")
        q = quest("flag_rules:\n  relit: {npc_present: [npc-g]}\n")
        errs = errors({"z/npcs/g.md": gated, "z/quests/q.md": q})
        self.assertTrue(any("circular" in e and "relit" in e for e in errs), errs)
        q2 = quest("flag_rules:\n  a: {requires_flags: [b]}\n  b: {requires_flags: [a]}\n")
        self.assertTrue(any("circular" in e for e in errors({"z/quests/q.md": q2})))

    def test_unlistable_directory_reported(self):
        with TempPack({"z/npcs/a.md": npc()}) as root:
            real = Path.iterdir

            def boom(self):
                if self.name == "npcs":
                    raise PermissionError(13, "Permission denied")
                return real(self)
            with mock.patch.object(Path, "iterdir", boom):
                report, code = S.run_audit(root, strict=True)
            self.assertEqual(code, 1)
            self.assertIn("cannot be listed", report)

    def test_dangling_manifest_reported(self):
        with TempPack({"world-pack.yaml": WP, "sub/z/environment.yaml": ENV}) as root:
            os.symlink(root / "missing.yaml", root / "sub/world-pack.yaml")
            errs = S.load_zone(root / "sub/z", root).errors
            self.assertTrue(any("world-pack.yaml" in e for e in errs), errs)

    def test_final_commit_rejection_discards(self):
        w = world(20)
        llm = FakeLLM([{**PLAN, "set_flags": ["mw_shallows_relit"]}, NO_CAST])
        s = S.Session(w, llm)
        real = w.check_flags
        calls = {"n": 0}

        def flaky(proposals, cast):
            calls["n"] += 1
            if calls["n"] >= 3:  # plan check, writer preview pass; final check rejects
                return [], ["forced"]
            return real(proposals, cast)
        w.check_flags = flaky
        self.assertTrue(s.act("x").startswith(S.DISCARDED_TURN))
        self.assertEqual((w.flags, w.minute, s.history, s.last_plan), (set(), 20, [], None))


class RetryAndAuditEdgeCasesTests(unittest.TestCase):
    MET = {"z/npcs/a.md": npc(), "z/quests/q.md": quest("flag_rules:\n  met: {npc_present: [npc-a]}\n")}

    def test_flag_rejection_is_never_retried(self):
        tp, w = make_world(self.MET)
        try:
            p1 = {**PLAN, "beat": "A 出現", "on_stage": [], "set_flags": ["met"]}
            llm = FakeLLM([p1, {**p1, "on_stage": ["A"]}])
            self.assertTrue(S.Session(w, llm).act("x").startswith(S.DISCARDED_TURN))
            self.assertEqual(len(llm.calls), 1)
            ok_plan = {**p1, "on_stage": ["A"]}
            empty = {"narration": "A 站在塔下。", "present": [], "dialogue": [], "choices": ["a", "b"]}
            llm2 = FakeLLM([ok_plan, empty, {**empty, "present": ["A"]}])
            self.assertTrue(S.Session(w, llm2).act("x").startswith(S.DISCARDED_TURN))
            self.assertEqual(len(llm2.calls), 2)
            self.assertEqual(w.flags, set())
        finally:
            tp.__exit__()

    def test_mutually_exclusive_prerequisites_reported(self):
        q = quest("flag_rules:\n  a: {excludes_flags: [b]}\n  b: {}\n  epilogue: {requires_flags: [a, b]}\n")
        errs = errors({"z/quests/q.md": q})
        self.assertTrue(any("epilogue" in e and "mutually exclusive" in e for e in errs), errs)

    def test_discovery_errors_fail_strict(self):
        with TempPack({"other/x.txt": "x"}) as root:
            real = os.scandir

            def guarded(path="."):
                if str(path).endswith("other"):
                    raise PermissionError(13, "Permission denied", str(path))
                return real(path)
            with mock.patch("os.scandir", guarded):
                report, code = S.run_audit(root, strict=True)
            self.assertEqual(code, 1)
            self.assertIn("discovery", report)

    def test_entry_inspection_error_recorded(self):
        with TempPack({"z/npcs/a.md": npc()}) as root:
            real = S.safe_file

            def boom(path, r):
                if path.name == "a.md":
                    raise PermissionError(13, "Permission denied")
                return real(path, r)
            with mock.patch.object(S, "safe_file", boom):
                report, code = S.run_audit(root, strict=True)
            self.assertEqual(code, 1)
            self.assertIn("cannot be inspected", report)

    def test_commit_rejection_rolls_back(self):
        w = world(20)
        s = S.Session(w, FakeLLM([{**PLAN, "set_flags": ["mw_shallows_relit"]}, NO_CAST]))
        real = w.commit_flags

        def reject(proposals, cast):
            acc, _ = real(proposals, cast)
            return acc, ["forced"]
        w.commit_flags = reject
        self.assertTrue(s.act("x").startswith(S.DISCARDED_TURN))
        self.assertEqual((w.flags, w.minute, s.history), (set(), 20, []))


class PhaseAndExclusionEdgeCasesTests(unittest.TestCase):
    def test_out_of_phase_claim_cannot_survive_as_text(self):
        w = world(0)  # morning_mist: relit is not settable yet
        p1 = {**PLAN, "beat": "燈全亮了", "set_flags": ["mw_shallows_relit"]}
        p2 = {**p1, "set_flags": []}
        s = S.Session(w, FakeLLM([p1, p2]))
        out = s.act("點燈")
        self.assertTrue(out.startswith(S.DISCARDED_TURN))
        self.assertIn("條件不符", out)
        self.assertEqual((w.flags, w.minute), (set(), 0))
        r1 = {**NO_CAST, "narration": "燈全亮了。", "present": [], "set_flags": ["mw_shallows_relit"]}
        r2 = {**r1, "set_flags": []}
        self.assertTrue(S.Session(w, FakeLLM([r1, r2]), plan=False).act("點燈").startswith(S.DISCARDED_TURN))
        self.assertEqual(w.minute, 0)

    def test_self_exclusion_does_not_crash_audit(self):
        q = quest("flag_rules:\n  a: {excludes_flags: [a]}\n")
        with TempPack({"z/quests/q.md": q}) as root:
            report, code = S.run_audit(root, strict=True)
            self.assertEqual(code, 1)
            self.assertIn("refers to itself", report)

    def test_npc_requiring_exclusive_pair_reported(self):
        g = npc("npc-g", "G", extra="appears_when: {requires_flags: [a, b]}\n")
        q = quest("flag_rules:\n  a: {excludes_flags: [b]}\n  b: {}\n")
        errs = errors({"z/npcs/g.md": g, "z/quests/q.md": q})
        self.assertTrue(any("can never appear" in e for e in errs), errs)


class ProposalReuseEdgeCasesTests(unittest.TestCase):
    OIL = {"z/quests/q.md": quest("flag_rules:\n  relit: {phases: [afternoon]}\n  oil: {}\n")}

    def test_replacement_flag_cannot_carry_rejected_text(self):
        tp, w = make_world(self.OIL)  # minute 0 = morning: relit not yet possible, oil is
        try:
            p1 = {**PLAN, "beat": "燈全亮了", "set_flags": ["relit"]}
            p2 = {**p1, "set_flags": ["oil"]}
            self.assertTrue(S.Session(w, FakeLLM([p1, p2])).act("x").startswith(S.DISCARDED_TURN))
            r1 = {**NO_CAST, "narration": "燈全亮了。", "set_flags": ["relit"]}
            r2 = {**r1, "set_flags": ["oil"]}
            self.assertTrue(S.Session(w, FakeLLM([r1, r2]), plan=False).act("x").startswith(S.DISCARDED_TURN))
            self.assertEqual(w.flags, set())
        finally:
            tp.__exit__()

    def test_format_error_does_not_hide_rejected_proposal(self):
        tp, w = make_world(self.OIL)
        try:
            p1 = {**PLAN, "beat": "燈全亮了", "on_stage": ["Nobody"], "set_flags": ["relit"]}   # invalid cast + bad flag
            p2 = {**PLAN, "beat": "燈全亮了"}
            self.assertTrue(S.Session(w, FakeLLM([p1, p2])).act("x").startswith(S.DISCARDED_TURN))
            r1 = {**NO_CAST, "narration": "燈全亮了。", "choices": ["only one"], "set_flags": ["relit"]}
            r2 = {**NO_CAST, "narration": "燈全亮了。", "set_flags": []}
            self.assertTrue(S.Session(w, FakeLLM([r1, r2]), plan=False).act("x").startswith(S.DISCARDED_TURN))
        finally:
            tp.__exit__()

    def test_blank_rule_rejected(self):
        errs = errors({"z/quests/q.md": quest("flag_rules:\n  relit:\n")})
        self.assertTrue(any("write {} for an unconditional rule" in e for e in errs), errs)

    def test_discard_notes_include_final_reason(self):
        tp, w = make_world(self.OIL)
        try:
            class Seq:
                def __init__(self):
                    self.n = 0

                def chat_json(self, *a, **k):
                    self.n += 1
                    if self.n == 1:
                        raise TimeoutError("slow")
                    return {**NO_CAST, "narration": "燈全亮了。", "set_flags": ["relit"]}
            out = S.Session(w, Seq(), plan=False).act("x")
            self.assertTrue(out.startswith(S.DISCARDED_TURN))
            self.assertIn("slow", out)
            self.assertIn("條件", out)
        finally:
            tp.__exit__()

    def test_boundary_reached_through_symlinked_path(self):
        with TempPack({}) as root:
            alias = Path(tempfile.gettempdir()) / f"seed-alias-{os.getpid()}"
            os.symlink(root, alias)
            self.addCleanup(alias.unlink)
            self.assertEqual(S.load_zone(alias / "z", alias).errors, [])
            self.assertEqual(S.run_audit(alias, strict=True)[1], 0)


class MixedProposalEdgeCasesTests(unittest.TestCase):
    OIL = ProposalReuseEdgeCasesTests.OIL

    def test_mixed_and_malformed_lists(self):
        tp, w = make_world(self.OIL)
        try:
            p1 = {**PLAN, "beat": "燈全亮了", "set_flags": ["relit", "oil"]}
            p2 = {**p1, "set_flags": ["oil"]}
            self.assertTrue(S.Session(w, FakeLLM([p1, p2])).act("x").startswith(S.DISCARDED_TURN))
            p3 = {**PLAN, "beat": "燈全亮了", "set_flags": ["relit", None]}
            self.assertTrue(S.Session(w, FakeLLM([p3, {**PLAN, "beat": "燈全亮了"}])).act("x").startswith(S.DISCARDED_TURN))
            r1 = {**NO_CAST, "narration": "燈全亮了。", "set_flags": ["relit", "oil"]}
            r2 = {**r1, "set_flags": ["oil"]}
            self.assertTrue(S.Session(w, FakeLLM([r1, r2]), plan=False).act("x").startswith(S.DISCARDED_TURN))
            self.assertEqual(w.flags, set())
        finally:
            tp.__exit__()

    def test_prose_violation_does_not_hide_rejected_flag(self):
        tp, w = make_world(self.OIL)
        try:
            r1 = {**NO_CAST, "narration": "燈全亮了。", "choices": ["施放火球", "離開"], "set_flags": ["relit"]}
            r2 = {**NO_CAST, "narration": "燈全亮了。", "choices": ["點燈", "離開"], "set_flags": []}
            self.assertTrue(S.Session(w, FakeLLM([r1, r2]), plan=False).act("x").startswith(S.DISCARDED_TURN))
            self.assertEqual(w.minute, 0)
        finally:
            tp.__exit__()

    def test_root_with_symlink_and_dotdot(self):
        files = {"base/work/x.txt": "x", "base/upstream/world-pack.yaml": WP, "base/upstream/z/environment.yaml": ENV}
        with TempPack(files, base=False) as root:
            os.symlink(root / "base/work", root / "cwdlink")
            weird = root / "cwdlink" / ".." / "upstream"   # like /proc/self/cwd/../upstream
            self.assertEqual(S.load_zone(weird / "z", weird).errors, [])
            self.assertEqual(S.run_audit(weird, strict=True)[1], 0)
            with self.assertRaises(SystemExit):
                S.load_zone(weird / "z" / ".." / ".." / "work", weird)


class MalformedProposalEdgeCasesTests(unittest.TestCase):
    OIL = ProposalReuseEdgeCasesTests.OIL

    def test_null_set_flags_taints_text(self):
        tp, w = make_world(self.OIL)
        try:
            p1 = {**PLAN, "beat": "燈全亮了", "set_flags": None}
            self.assertTrue(S.Session(w, FakeLLM([p1, {**p1, "set_flags": []}])).act("x").startswith(S.DISCARDED_TURN))
            r1 = {**NO_CAST, "narration": "燈全亮了。", "set_flags": None}
            self.assertTrue(S.Session(w, FakeLLM([r1, {**r1, "set_flags": []}]), plan=False).act("x")
                            .startswith(S.DISCARDED_TURN))
        finally:
            tp.__exit__()

    def test_planned_writer_cannot_propose_then_reuse(self):
        tp, w = make_world(self.OIL)
        try:
            r1 = {**NO_CAST, "narration": "燈全亮了。", "set_flags": ["relit"]}
            r2 = {**NO_CAST, "narration": "燈全亮了。"}
            self.assertTrue(S.Session(w, FakeLLM([PLAN, r1, r2])).act("x").startswith(S.DISCARDED_TURN))
            self.assertEqual(w.minute, 0)
        finally:
            tp.__exit__()

    def test_exact_ids_remembered(self):
        tp, w = make_world(self.OIL)
        try:
            r1 = {**NO_CAST, "narration": "油送到了。", "set_flags": ["oil（需要在場：誰）"]}
            r2 = {**r1, "set_flags": ["oil"]}
            self.assertTrue(S.Session(w, FakeLLM([r1, r2]), plan=False).act("x").startswith(S.DISCARDED_TURN))
            self.assertNotIn("oil", w.flags)
        finally:
            tp.__exit__()

    def test_duplicate_json_keys_detected(self):
        tp, w = make_world(self.OIL)
        try:
            llm = S.LLM("http://127.0.0.1:9/v1", "m")

            class Resp(io.BytesIO):
                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    self.close()

            body = '{"narration":"燈全亮了。","present":[],"dialogue":[],"choices":["a","b"],"set_flags":["relit"],"set_flags":[]}'
            env1 = json.dumps({"choices": [{"message": {"content": body}}]}).encode()
            ok_body = '{"narration":"燈全亮了。","present":[],"dialogue":[],"choices":["a","b"],"set_flags":[]}'
            env2 = json.dumps({"choices": [{"message": {"content": ok_body}}]}).encode()
            with mock.patch.object(llm.opener, "open", side_effect=[Resp(env1), Resp(env2)]):
                out = S.Session(w, llm, plan=False).act("x")
            self.assertTrue(out.startswith(S.DISCARDED_TURN))
        finally:
            tp.__exit__()

    def test_zone_id_mismatch(self):
        env = ENV + "zone_id: zone-001\n"
        errs = errors({"z/environment.yaml": env, "z/quests/q.md": quest("zone_id: zone-002\nflag_rules: {p: {}}\n"),
                       "z/README.md": "---\nzone_id: zone-009\n---\n"})
        self.assertTrue(any("quests/q.md: zone_id" in e for e in errs), errs)
        self.assertTrue(any("README.md: zone_id" in e for e in errs), errs)

    def test_dotdot_in_canonical_spelling_refused(self):
        with TempPack({"z/environment.yaml": ENV}) as root:
            real = Path(os.path.realpath(root))
            with self.assertRaises(SystemExit):
                S.load_zone(real / "z" / ".." / "z", root)


class OverLimitAndDuplicateKeyEdgeCasesTests(unittest.TestCase):
    def test_over_limit_flag_list_discards(self):
        files = {"z/npcs/a.md": npc(), "z/quests/q.md": quest("flag_rules:\n  met: {npc_present: [npc-a]}\n  free: {}\n")}
        tp, w = make_world(files)
        try:
            llm = FakeLLM([{**PLAN, "set_flags": ["met", "free"]}, PLAN, NO_CAST])
            self.assertTrue(S.Session(w, llm).act("x").startswith(S.DISCARDED_TURN))
            self.assertEqual(len(llm.calls), 1)
            r = {**NO_CAST, "present": [], "set_flags": ["met", "free"]}
            llm2 = FakeLLM([r, {**NO_CAST, "set_flags": []}])
            self.assertTrue(S.Session(w, llm2, plan=False).act("x").startswith(S.DISCARDED_TURN))
            self.assertEqual(len(llm2.calls), 1)
        finally:
            tp.__exit__()

    def test_any_duplicate_json_key_discards(self):
        with self.assertRaises(S.DuplicateKeyError):
            json.loads('{"present":["A"],"present":[]}', object_pairs_hook=S._pairs_hook)
        with self.assertRaises(S.DuplicateKeyError):
            json.loads('{"dialogue":[{"speaker":"A","speaker":"B","line":"x"}]}', object_pairs_hook=S._pairs_hook)

    def test_environment_zone_id_required_when_declared_elsewhere(self):
        errs = errors({"z/quests/q.md": quest("zone_id: zone-002\nflag_rules: {p: {}}\n")})
        self.assertTrue(any("zone_id is required" in e for e in errs), errs)


class RequiredFieldEdgeCasesTests(unittest.TestCase):
    def test_missing_required_set_flags_is_terminal(self):
        w = world(20)
        no_flags_plan = {k: v for k, v in PLAN.items() if k != "set_flags"}
        llm = FakeLLM([no_flags_plan, PLAN, NO_CAST])
        self.assertTrue(S.Session(w, llm).act("x").startswith(S.DISCARDED_TURN))
        self.assertEqual(len(llm.calls), 1)
        llm2 = FakeLLM([NO_CAST, {**NO_CAST, "set_flags": []}])
        self.assertTrue(S.Session(w, llm2, plan=False).act("x").startswith(S.DISCARDED_TURN))
        self.assertEqual(len(llm2.calls), 1)

    def test_malformed_cast_still_judged_per_entry(self):
        w = world(20)  # 小芮 is gated
        llm = FakeLLM([{**PLAN, "on_stage": ["小芮", None]}, PLAN, NO_CAST])
        out = S.Session(w, llm).act("x")
        self.assertTrue(out.startswith(S.DISCARDED_TURN))
        self.assertEqual(len(llm.calls), 1)

    def test_only_leading_think_block_stripped(self):
        llm = S.LLM("http://127.0.0.1:9/v1", "m")

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.close()

        inner = '{"a":"<think>","a":"x","b":"</think>"}'
        env = json.dumps({"choices": [{"message": {"content": inner}}]}).encode()
        with mock.patch.object(llm.opener, "open", return_value=Resp(env)):
            with self.assertRaises(S.DuplicateKeyError):
                llm.chat_json([], {}, "t")
        lead = json.dumps({"choices": [{"message": {"content": "<think>hmm</think>{\"ok\": 1}"}}]}).encode()
        with mock.patch.object(llm.opener, "open", return_value=Resp(lead)):
            self.assertEqual(llm.chat_json([], {}, "t"), {"ok": 1})


class WrappedResponseEdgeCasesTests(unittest.TestCase):
    OIL = ProposalReuseEdgeCasesTests.OIL

    def _llm(self, contents):
        llm = S.LLM("http://127.0.0.1:9/v1", "m")

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.close()

        bodies = [Resp(json.dumps({"choices": [{"message": {"content": c}}]}).encode()) for c in contents]
        return llm, mock.patch.object(llm.opener, "open", side_effect=bodies)

    def test_wrappers_cannot_hide_rejected_flags(self):
        tp, w = make_world(self.OIL)  # morning: relit not settable
        try:
            bad_plan = json.dumps({**PLAN, "beat": "燈全亮了", "set_flags": ["relit"]}, ensure_ascii=False)
            good_plan = json.dumps({**PLAN, "beat": "燈全亮了"}, ensure_ascii=False)
            good_turn = json.dumps(NO_CAST, ensure_ascii=False)
            for wrapped in ("[" + bad_plan + "]", bad_plan + " 以上是規劃"):
                llm, patch = self._llm([wrapped, good_plan, good_turn])
                with patch:
                    self.assertTrue(S.Session(w, llm).act("x").startswith(S.DISCARDED_TURN), wrapped)
            bad_turn = json.dumps({**NO_CAST, "narration": "燈全亮了。", "set_flags": ["relit"]}, ensure_ascii=False)
            fallback = json.dumps({**NO_CAST, "narration": "燈全亮了。", "set_flags": []}, ensure_ascii=False)
            for wrapped in ("[" + bad_turn + "]", bad_turn + "（完）"):
                llm, patch = self._llm([wrapped, fallback])
                with patch:
                    self.assertTrue(S.Session(w, llm, plan=False).act("x").startswith(S.DISCARDED_TURN), wrapped)
                plan_writer = json.dumps({**NO_CAST, "set_flags": ["relit"]}, ensure_ascii=False)
                llm, patch = self._llm([good_plan, "[" + plan_writer + "]", good_turn])
                with patch:
                    self.assertTrue(S.Session(w, llm).act("x").startswith(S.DISCARDED_TURN))
            self.assertEqual((w.flags, w.minute), (set(), 0))
        finally:
            tp.__exit__()

    def test_clean_wrapper_is_just_a_format_retry(self):
        w = world(20)
        llm, patch = self._llm(["[" + json.dumps(PLAN) + "]", json.dumps(PLAN), json.dumps(NO_CAST, ensure_ascii=False)])
        with patch:
            out = S.Session(w, llm).act("x")
        self.assertIn("風很冷", out)


class BoundedWorkTests(unittest.TestCase):
    """Parsing and discovery stay bounded: one bad file is an error, never an exception."""

    def test_duplicate_yaml_keys_are_rejected(self):
        with self.assertRaises(S.yaml.YAMLError):
            S.load_yaml("a: 1\na: 2\n")

    def test_large_mapping_still_rejects_a_duplicate(self):
        keys = "".join(f"k{i}: {i}\n" for i in range(5000))
        data = S.load_yaml(keys)
        self.assertEqual(len(data), 5000)
        with self.assertRaises(S.yaml.YAMLError):
            S.load_yaml(keys + "k4999: 0\n")

    def test_deeply_nested_yaml_is_a_file_error(self):
        deep = "[" * 50_000 + "]" * 50_000
        with self.assertRaises(S.yaml.YAMLError):
            S.load_yaml(deep)
        errs = errors({"z/environment.yaml": deep})
        self.assertTrue(any("environment.yaml" in e for e in errs), errs)
        self.assertFalse(any("Traceback" in e for e in errs), errs)

    def test_deeply_nested_frontmatter_is_a_file_error(self):
        deep = "[" * 50_000 + "]" * 50_000
        errs = errors({"z/README.md": "---\n" + deep + "\n---\n\n# z\n"})
        self.assertTrue(any("README.md" in e for e in errs), errs)

    def test_audit_reports_a_deeply_nested_zone_instead_of_raising(self):
        deep = "[" * 50_000 + "]" * 50_000
        with TempPack({"z/environment.yaml": deep}) as root:
            report, code = S.run_audit(root, strict=True)
        self.assertEqual(code, 1)
        self.assertIn("✗ z", report)

    def test_audit_zone_walk_is_capped(self):
        with TempPack({}) as root:
            for index in range(3):
                zone = root / f"z{index}" / "zones" / "zone"
                zone.mkdir(parents=True)
                (zone / "environment.yaml").write_text(ENV, encoding="utf-8")
            self.assertEqual(len(S.find_zone_dirs(root)), 4)
            self.assertEqual(len(S.find_zone_dirs(root, max_zones=2)), 2)
            report, code = S.run_audit(root, strict=True, max_zones=2)
        self.assertEqual(code, 1)
        self.assertIn("cap", report)
        self.assertIn("discovery", report)

    def test_audit_zone_cap_at_the_exact_count_is_not_an_error(self):
        with TempPack({}) as root:
            self.assertEqual(len(S.find_zone_dirs(root)), 1)
            errors_found: list[str] = []
            self.assertEqual(len(S.find_zone_dirs(root, errors_found, max_zones=1)), 1)
            self.assertEqual(errors_found, [])
            report, code = S.run_audit(root, strict=True, max_zones=1)
        self.assertEqual(code, 0, report)


class ValidationLimitsTests(unittest.TestCase):
    """The optional budgets the MCP server passes: bounded work, same file-level errors."""

    LIMITS = S.ValidationLimits()

    def test_the_command_line_still_accepts_anchors_and_aliases(self):
        self.assertEqual(S.load_yaml("a: &x 1\nb: *x\n"), {"a": 1, "b": 1})
        with self.assertRaises(S.yaml.YAMLError):
            S.load_yaml("a: &x 1\nb: *x\n", self.LIMITS)

    def test_an_alias_bomb_is_refused_without_expanding(self):
        bomb = ("a: &a [x, x, x, x, x]\n"
                "b: &b [*a, *a, *a, *a, *a]\n"
                "c: &c [*b, *b, *b, *b, *b]\n"
                "d: *c\n")
        with self.assertRaises(S.yaml.YAMLError):
            S.load_yaml(bomb, self.LIMITS)

    def test_the_node_budget_is_enforced(self):
        document = "values: [" + ", ".join(["x"] * 200) + "]\n"
        self.assertEqual(len(S.load_yaml(document, self.LIMITS)["values"]), 200)
        with self.assertRaises(S.yaml.YAMLError) as caught:
            S.load_yaml(document, S.ValidationLimits(yaml_nodes=50))
        self.assertIn("nodes", str(caught.exception))

    def test_the_depth_budget_is_enforced(self):
        deep = "[" * 100 + "]" * 100
        with self.assertRaises(S.yaml.YAMLError) as caught:
            S.load_yaml(deep, S.ValidationLimits(yaml_depth=10))
        self.assertIn("nesting", str(caught.exception))
        self.assertEqual(len(S.load_yaml(deep, S.ValidationLimits(yaml_depth=200))), 1)

    def test_an_invalid_unicode_scalar_is_a_file_error(self):
        with self.assertRaises(S.yaml.YAMLError) as caught:
            S.load_yaml('name: "a\\uD800"\n', self.LIMITS)
        self.assertIn("Unicode scalar", str(caught.exception))
        errs = errors({"z/README.md": '---\nzone_id: "a\\uD800"\nname: "z"\n---\n\n# z\n'})
        self.assertTrue(any("README.md" in e for e in errs), errs)
        self.assertFalse(any("Traceback" in e for e in errs), errs)

    def test_a_very_large_integer_is_not_a_number(self):
        huge = 10 ** 400
        self.assertFalse(S._is_num(huge))
        self.assertIsNone(S._num(huge))
        self.assertTrue(S._is_num(1.5))
        env = ENV.replace("temperature_c: 17", "temperature_c: " + "9" * 400)
        errs = errors({"z/environment.yaml": env})
        self.assertTrue(any("temperature_c" in e for e in errs), errs)

    def test_the_flag_budget_stops_the_reference_analysis(self):
        quest = ("---\nquest_id: q\ntitle: T\n---\n\n# q\n"
                 + "".join(f"world_flag.f{n} = true\n" for n in range(120)))
        with TempPack({"z/quests/q.md": quest}) as root:
            zone = S.load_zone(root / "z", boundary=root)
            self.assertFalse(any("world flags" in e for e in zone.errors), zone.errors)
            zone = S.load_zone(root / "z", boundary=root, limits=S.ValidationLimits(max_flags=10))
        self.assertTrue(any("world flags" in e for e in zone.errors), zone.errors)

    def test_run_audit_passes_the_limits_through(self):
        deep = "[" * 5000 + "]" * 5000
        with TempPack({"z/environment.yaml": deep}) as root:
            report, code = S.run_audit(root, strict=True, limits=self.LIMITS)
        self.assertEqual(code, 1)
        self.assertIn("✗ z", report)
        self.assertIn("nesting", report)

    def test_diagnostics_are_bounded(self):
        value = {"k" * 1000: ["v"] * 1000}
        text = S._short_repr(value)
        self.assertLessEqual(len(text), S.MAX_DIAGNOSTIC_VALUE_CHARS + 1)
        self.assertLessEqual(len(S._short_repr("x" * 10_000)), S.MAX_DIAGNOSTIC_VALUE_CHARS + 4)
        errs = errors({"z/README.md": "---\n" + "y" * 900 + ": 1\n---\n\n# z\n"})
        self.assertTrue(any("unknown key" in e for e in errs), errs)
        self.assertTrue(all(len(e) < 1000 for e in errs), errs)

    def test_a_value_that_fits_is_shown_the_way_the_command_line_always_showed_it(self):
        for value in ([1, 2, {"a": "b"}], {"k": [1, 2]}, (1, 2), {1, 2}, [], {}, "text", 17, None):
            self.assertEqual(S._short_repr(value), repr(value))
        env = ENV.replace("temperature_c: 17", "temperature_c: [1, 2, {a: b}]")
        self.assertIn("environment.yaml.atmosphere.temperature_c: invalid value [1, 2, {'a': 'b'}]",
                      errors({"z/environment.yaml": env}))
        self.assertEqual(S._short_repr(["x"] * 1000), "<list of 1000 items>")      # more items than characters fit
        self.assertEqual(S._short_repr(b"x" * 1000), "<bytes of 1000 items>")
        cut = S._short_repr(["x" * 50] * 20)                                       # few items, a long repr: cut
        self.assertEqual((len(cut), cut[-1]), (S.MAX_DIAGNOSTIC_VALUE_CHARS + 1, "…"))


def zone_of(files, limits=None):
    """The loaded Zone (not just its errors), optionally with validation budgets."""
    with TempPack(files) as root:
        return S.load_zone(root / "z", root, limits=limits)


def frames_here() -> int:
    depth, frame = 0, sys._getframe()
    while frame is not None:
        depth, frame = depth + 1, frame.f_back
    return depth


class LowRecursionLimit:
    """Run a block with only `headroom` more Python frames than the caller already uses."""

    def __init__(self, headroom: int = 150):
        self.headroom = headroom

    def __enter__(self):
        self.saved = sys.getrecursionlimit()
        sys.setrecursionlimit(frames_here() + self.headroom)

    def __exit__(self, *exc):
        sys.setrecursionlimit(self.saved)


def chain_rules(length: int, loop_back: bool = False, prefix: str = "c") -> str:
    """c0000 requires c0001 requires ... : the head sorts first, so a recursive walk goes `length` deep."""
    rows = [f"  {prefix}{i:04d}: {{requires_flags: [{prefix}{i + 1:04d}]}}\n" for i in range(length - 1)]
    last = f"{prefix}{length - 1:04d}"
    rows.append(f"  {last}: {{requires_flags: [{prefix}0000]}}\n" if loop_back else f"  {last}: {{}}\n")
    return "".join(rows)


class FenceScanTests(unittest.TestCase):
    """A file of blank lines must cost time proportional to its size (it used to be quadratic)."""

    CARD = npc()

    def timed(self, text):
        started = time.perf_counter()
        errs = errors({"z/npcs/a.md": text})
        return errs, time.perf_counter() - started

    def test_a_fence_is_indented_by_spaces_and_tabs_only(self):
        self.assertEqual([m.start() for m in S.FENCE_LINE_RE.finditer("\n\n```")], [2])
        self.assertEqual([m.group(1) for m in S.FENCE_LINE_RE.finditer("a\n  ```\n\t~~~\n")], ["```", "~~~"])
        self.assertEqual(S.FENCE_LINE_RE.findall("x```\n"), [])          # not at the start of a line
        self.assertEqual(S.FENCE_LINE_RE.findall("\n \n \n"), [])

    def test_long_runs_of_blank_lines_are_scanned_in_linear_time(self):
        for filler in ("\n", " \n", "\t\n", " \t \n"):
            errs, took = self.timed(self.CARD + filler * 200_000)
            self.assertEqual(errs, [], filler)
            self.assertLess(took, 1.0, f"{filler!r}: {took:.2f}s")
            errs, took = self.timed(filler * 200_000)
            self.assertTrue(any("exactly one" in e for e in errs), errs)
            self.assertLess(took, 1.0, f"{filler!r}: {took:.2f}s")

    def test_blank_lines_between_the_fences_and_before_them_are_fine(self):
        text = "\n" * 50_000 + self.CARD + "\n" * 50_000
        errs, took = self.timed(text)
        self.assertEqual(errs, [])
        self.assertLess(took, 1.0)

    def test_a_flood_of_fence_lines_is_refused_without_running_the_block_pattern(self):
        for flood in ("```yaml\n" * 100_000, "~~~\n" * 100_000, ("```yaml\na: 1\n") * 50_000):
            errs, took = self.timed(flood)
            self.assertTrue(any("exactly one" in e for e in errs), errs)
            self.assertLess(took, 1.0, f"{took:.2f}s")

    def test_the_error_for_a_wrong_fence_count_is_unchanged(self):
        for text in (self.CARD + "```\n", self.CARD + "~~~\n", self.CARD.replace("```", "~~~"), "no fence at all\n"):
            errs, _ = self.timed(text)
            self.assertEqual(sum("exactly one" in e for e in errs), 1, errs)


class MalformedYamlTagTests(unittest.TestCase):
    """PyYAML's scalar constructors trust their input; a bad value must be this file's error."""

    BAD_SCALARS = ("a: !!int ''", "a: !!bool hi", "a: !!timestamp abc", "a: !!float ''", "a: !!int zz")
    LIMITS = S.ValidationLimits()

    def test_malformed_scalars_are_yaml_errors_with_and_without_limits(self):
        for document in self.BAD_SCALARS:
            for limits in (None, self.LIMITS):
                with self.assertRaises(S.yaml.YAMLError, msg=(document, limits)):
                    S.load_yaml(document, limits)

    def test_the_errors_name_the_problem_not_a_traceback(self):
        for document, needle in (("a: !!int ''", "IndexError"), ("a: !!bool hi", "KeyError")):
            with self.assertRaises(S.yaml.YAMLError) as caught:
                S.load_yaml(document)
            self.assertIn(needle, str(caught.exception))
            self.assertIn("tag", str(caught.exception))

    def test_unsupported_explicit_tags_are_refused_by_the_guarded_loader(self):
        for document in ("a: !!timestamp 2020-01-01", "a: !!timestamp abc", "a: !!binary aGk=",
                         "a: !!set {x}", "a: !!omap [x: 1]", "a: !!pairs [x: 1]", "a: !local 1",
                         "- !!timestamp 2020-01-01", "a: {b: !!set {c}}", "%TAG !e! tag:yaml.org,2002:\n---\na: !e!timestamp abc"):
            with self.assertRaises(S.yaml.YAMLError, msg=document) as caught:
                S.load_yaml(document, self.LIMITS)
            self.assertIn("not accepted", str(caught.exception), document)

    def test_the_supported_explicit_tags_still_work(self):
        doc = ("a: !!str 123\nb: !!int '12'\nc: !!float '1.5'\nd: !!bool true\ne: !!null ''\n"
               "f: !!seq [1, 2]\ng: !!map {h: 1}\ni: ! 12\n")
        expected = {"a": "123", "b": 12, "c": 1.5, "d": True, "e": None, "f": [1, 2], "g": {"h": 1}, "i": 12}
        self.assertEqual(S.load_yaml(doc, self.LIMITS), expected)
        self.assertEqual(S.load_yaml(doc), expected)

    def test_the_command_line_loader_keeps_accepting_unsupported_but_well_formed_tags(self):
        self.assertEqual(S.load_yaml("a: !!set {x}"), {"a": {"x"}})

    def test_every_file_kind_reports_it_as_a_file_error(self):
        sites = {
            "world-pack.yaml": {"world-pack.yaml": "display_name: !!int ''\nruleset:\n  magic_system: none\n"},
            "environment.yaml": {"z/environment.yaml": ENV.replace("temperature_c: 17", "temperature_c: !!bool hi")},
            "README.md": {"z/README.md": "---\nzone_id: !!int ''\nname: z\n---\n\n# z\n"},
            "npcs/a.md": {"z/npcs/a.md": npc(extra="role: !!timestamp abc\n")},
            "quests/q.md": {"z/quests/q.md": "---\nquest_id: !!bool hi\n---\n\n# q\n"},
        }
        for site, files in sites.items():
            for limits in (None, self.LIMITS):
                if site == "world-pack.yaml":
                    with TempPack(files, base=False) as root:
                        (root / "z").mkdir()
                        (root / "z" / "environment.yaml").write_text(ENV, encoding="utf-8")
                        errs = S.load_zone(root / "z", root, limits=limits).errors
                else:
                    errs = zone_of(files, limits).errors
                self.assertTrue(any(site in e and ("does not parse" in e or "yaml" in e) for e in errs),
                                (site, limits, errs))
                self.assertFalse(any("Traceback" in e for e in errs), errs)

    def test_audit_reports_the_zone_instead_of_raising(self):
        with TempPack({"z/environment.yaml": ENV.replace("temperature_c: 17", "temperature_c: !!int ''")}) as root:
            for limits in (None, self.LIMITS):
                report, code = S.run_audit(root, strict=True, limits=limits)
                self.assertEqual(code, 1)
                self.assertIn("environment.yaml: does not parse", report)


class NumberLengthTests(unittest.TestCase):
    """A number is one node however long it is, and building it can cost far more than reading it: a
    sexagesimal integer (`1:1:1:...`) is quadratic. The guarded loader refuses one past `yaml_number_chars`."""

    LIMITS = S.ValidationLimits()

    def refused(self, document: str) -> None:
        with self.assertRaises(S.yaml.YAMLError, msg=document[:40]) as caught:
            S.load_yaml(document, self.LIMITS)
        self.assertIn("a number is longer than 64 characters", str(caught.exception))

    def test_the_length_is_counted_on_the_text_whatever_the_spelling(self):
        self.assertEqual(self.LIMITS.yaml_number_chars, 64)
        for literal in ("1:" * 40 + "1", "0x" + "f" * 64, "1" * 65, "-" + "1" * 64, "1_" * 64, "1." + "1" * 64,
                        "1:" * 40 + "1.0", "!!int " + "7" * 65, "!!float " + "1" * 65):
            with self.subTest(literal=literal[:24]):
                self.refused(f"a: {literal}\n")
                self.assertEqual(list(S.load_yaml(f"a: {literal}\n")), ["a"])      # the command line has no such limit

    def test_a_number_at_the_cap_is_still_a_number(self):
        for literal, value in (("1" * 64, int("1" * 64)), ("0x" + "f" * 62, int("f" * 62, 16)),
                               ("1." + "1" * 62, float("1." + "1" * 62)),
                               ("1:" * 31 + "1", sum(60 ** i for i in range(32)))):
            with self.subTest(literal=literal[:24]):
                self.assertEqual(S.load_yaml(f"a: {literal}\n", self.LIMITS), {"a": value})
        self.assertEqual(S.load_yaml("a: 12345678\n", S.ValidationLimits(yaml_number_chars=8)), {"a": 12345678})
        with self.assertRaises(S.yaml.YAMLError):
            S.load_yaml("a: 123456789\n", S.ValidationLimits(yaml_number_chars=8))

    def test_keys_and_nested_values_are_held_to_the_same_length(self):
        long = "9" * 65
        for document in (f"? {long}\n: 1", f"a: [1, {long}]", f"a: {{b: {long}}}", f"- {long}", f"a:\n  - b: [{long}]"):
            self.refused(document + "\n")

    def test_a_refused_number_is_never_constructed(self):
        """Not 'it was quick enough here': the PyYAML constructor, where the quadratic work is, is not reached."""
        def must_not_run(loader, node):
            raise AssertionError("a number was constructed")
        patched = {S._YAML_CORE + name: must_not_run for name in ("int", "float")}
        with mock.patch.dict(S._UniqueKeyLoader.yaml_constructors, patched):
            self.refused("a: " + ":".join(["1"] * 100_000) + "\n")          # one node of 200,000 characters
            self.refused("a: " + ":".join(["1"] * 100_000) + ".0\n")
            with self.assertRaises(AssertionError):                           # control: a short number does reach it
                S.load_yaml("a: 12\n", self.LIMITS)

    def test_it_is_that_files_error_wherever_the_number_is(self):
        number = ":".join(["1"] * 80)
        sites = {
            "world-pack.yaml": {"world-pack.yaml": WP + f"x: {number}\n"},
            "environment.yaml": {"z/environment.yaml": ENV.replace("temperature_c: 17", f"temperature_c: {number}")},
            "README.md": {"z/README.md": f"---\nzone_id: z\nname: z\nx: {number}\n---\n\n# z\n"},
            "npcs/a.md": {"z/npcs/a.md": npc(extra=f"height_m: {number}\n")},
            "quests/q.md": {"z/quests/q.md": quest(f"quest_id: q\nrecommended_level: {number}\n")},
        }
        for site, files in sites.items():
            errs = zone_of(files, self.LIMITS).errors
            self.assertTrue(any(site in e and "does not parse" in e and "longer than 64" in e for e in errs), (site, errs))
            self.assertFalse(any("Traceback" in e for e in errs), errs)
            with TempPack(files) as root:
                report = S.run_audit_report(root, strict=True, limits=self.LIMITS)
            self.assertEqual((report.failed, report.code), (1, 1), site)
            self.assertIn("longer than 64", report.text)


class FlagAnalysisBudgetTests(unittest.TestCase):
    """The prerequisite analysis is iterative, sized before it is built, and bounded as it runs."""

    LIMITS = S.ValidationLimits()

    def chain_zone(self, length, limits, **kw):
        return zone_of({"z/quests/q.md": quest("flag_rules:\n" + chain_rules(length, **kw))}, limits)

    def test_a_long_acyclic_chain_is_not_a_recursion_depth(self):
        for limits in (None, self.LIMITS):
            with LowRecursionLimit(150):
                zone = self.chain_zone(1100, limits)
            self.assertEqual(zone.errors, [], limits)

    def test_the_largest_allowed_chain_validates_quickly(self):
        started = time.perf_counter()
        zone = self.chain_zone(self.LIMITS.max_flags, self.LIMITS)
        self.assertEqual(zone.errors, [])
        self.assertLess(time.perf_counter() - started, 5.0)

    def test_a_cycle_at_the_end_of_a_long_chain_is_still_found_once_with_a_bounded_message(self):
        with LowRecursionLimit(150):
            zone = self.chain_zone(1100, self.LIMITS, loop_back=True)
        loops = [e for e in zone.errors if "circular" in e]
        self.assertEqual(len(loops), 1, zone.errors)
        self.assertLess(len(loops[0]), 400)
        self.assertIn("more", loops[0])
        self.assertTrue(loops[0].endswith("c0000"))
        full = [e for e in self.chain_zone(40, None, loop_back=True).errors if "circular" in e]
        self.assertEqual(full[0].count("→"), 40)            # the command line still prints the whole loop

    def test_many_back_edges_cannot_print_many_huge_loops(self):
        n = 600
        rows = "".join(f"  k{i:04d}: {{requires_flags: [k{(i + 1) % n:04d}, k{(i + 7) % n:04d}, k{(i + 31) % n:04d}]}}\n"
                       for i in range(n))
        zone = zone_of({"z/quests/q.md": quest("flag_rules:\n" + rows)}, self.LIMITS)
        self.assertLessEqual(len(zone.errors), self.LIMITS.max_diagnostics + 1)
        self.assertLess(max(len(e) for e in zone.errors), 400)

    def dense_conflicts(self, n=300, fanout=40):
        rows = ["  d000: {}\n"]
        for i in range(1, n):
            excluded = ", ".join(f"d{j:03d}" for j in range(0, i - 1)[:fanout])
            rows.append(f"  d{i:03d}: {{requires_flags: [d{i - 1:03d}], excludes_flags: [{excluded}]}}\n")
        return {"z/quests/q.md": quest("flag_rules:\n" + "".join(rows))}

    def test_dense_exclusion_conflicts_list_at_most_the_diagnostic_budget(self):
        files = self.dense_conflicts()
        started = time.perf_counter()
        zone = zone_of(files, self.LIMITS)
        took = time.perf_counter() - started
        self.assertLess(took, 5.0, f"{took:.2f}s")
        self.assertEqual(len(zone.errors), self.LIMITS.max_diagnostics + 1, zone.errors[-2:])
        self.assertIn("not listed", zone.errors[-1])
        self.assertEqual(sum("mutually exclusive" in e for e in zone.errors), self.LIMITS.max_diagnostics)
        self.assertLess(sum(len(e) for e in zone.errors), 64 * 1024)
        tiny = zone_of(files, S.ValidationLimits(max_diagnostics=3))
        self.assertEqual(len(tiny.errors), 4)
        self.assertIn("more than 3 cross-file problems", tiny.errors[-1])

    def test_dense_exclusion_conflicts_stay_within_a_memory_bound(self):
        files = self.dense_conflicts()
        with TempPack(files) as root:
            tracemalloc.start()
            try:
                S.load_zone(root / "z", root, limits=self.LIMITS)
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
        self.assertLess(peak, 48 * 1024 * 1024, f"peak {peak / 1e6:.1f} MB")

    def test_the_command_line_still_lists_every_conflict(self):
        zone = zone_of(self.dense_conflicts(n=60, fanout=10), None)
        clashes = [e for e in zone.errors if "mutually exclusive" in e]
        self.assertGreater(len(clashes), self.LIMITS.max_diagnostics)
        self.assertFalse(any("not listed" in e for e in zone.errors))

    def test_conflicts_are_listed_in_name_order_once_each(self):
        q = quest("flag_rules:\n  a: {excludes_flags: [c, b]}\n  b: {}\n  c: {}\n  e: {requires_flags: [a, b, c]}\n")
        errs = [e for e in errors({"z/quests/q.md": q}) if "mutually exclusive" in e]
        self.assertEqual(errs, [
            "flag_rules.e: prerequisites include mutually exclusive flags 'a' and 'b' (it can never unlock)",
            "flag_rules.e: prerequisites include mutually exclusive flags 'a' and 'c' (it can never unlock)"])

    def test_npc_appears_when_entries_count_against_the_edge_budget(self):
        flags = [f"n{i:02d}" for i in range(30)]
        files = {"z/quests/q.md": quest("flag_rules:\n" + "".join(f"  {f}: {{}}\n" for f in flags)),
                 "z/npcs/a.md": npc(extra="appears_when: {requires_flags: [" + ", ".join(flags) + "]}\n")}
        self.assertEqual(zone_of(files, S.ValidationLimits(max_edges=30)).errors, [])
        errs = zone_of(files, S.ValidationLimits(max_edges=29)).errors
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("appears_when edges", errs[0])

    def test_npc_present_is_charged_for_the_requirements_it_expands_to(self):
        flags = [f"e{i:02d}" for i in range(12)]
        npcs = {f"z/npcs/n{i}.md": npc(f"npc-{i}", f"N{i}", extra="appears_when: {requires_flags: [" + ", ".join(flags) + "]}\n")
                for i in range(5)}
        rules = ("flag_rules:\n  go: {npc_present: [" + ", ".join(f"npc-{i}" for i in range(5)) + "]}\n"
                 + "".join(f"  {f}: {{}}\n" for f in flags))
        files = {"z/quests/q.md": quest(rules), **npcs}
        explicit = 5 + 5 * 12                                   # the npc_present list and the appears_when lists
        self.assertLess(explicit, 100)
        expanded = 5 * 12
        self.assertEqual(zone_of(files, S.ValidationLimits(max_dependency_edges=expanded)).errors, [])
        errs = zone_of(files, S.ValidationLimits(max_dependency_edges=expanded - 1)).errors
        self.assertEqual(len(errs), 1, errs)
        self.assertIn(f"expand to {expanded} dependency edges", errs[0])

    def test_expansion_that_multiplies_is_refused_before_anything_is_built(self):
        flags = [f"m{i:03d}" for i in range(100)]
        npcs = {f"z/npcs/n{i:02d}.md": npc(f"npc-{i:02d}", f"N{i:02d}", extra="appears_when: {requires_flags: [" + ", ".join(flags) + "]}\n")
                for i in range(40)}
        every_npc = ", ".join(f"npc-{i:02d}" for i in range(40))
        rules = "flag_rules:\n" + "".join(f"  {f}: {{npc_present: [{every_npc}]}}\n" for f in flags[:50])
        rules += "".join(f"  {f}: {{}}\n" for f in flags[50:])
        files = {"z/quests/q.md": quest(rules), **npcs}
        started = time.perf_counter()
        zone = zone_of(files, self.LIMITS)
        self.assertLess(time.perf_counter() - started, 5.0)
        self.assertTrue(any("dependency edges" in e for e in zone.errors), zone.errors)
        self.assertLessEqual(len(zone.errors), 3)

    def test_the_work_budget_is_one_bounded_error(self):
        rows = [f"  w{i:03d}: {{requires_flags: [w{i + 1:03d}], excludes_flags: [zz]}}\n" for i in range(199)]
        rows += ["  w199: {excludes_flags: [zz]}\n", "  zz: {}\n"]
        files = {"z/quests/q.md": quest("flag_rules:\n" + "".join(rows))}
        self.assertEqual(zone_of(files, self.LIMITS).errors, [])
        errs = zone_of(files, S.ValidationLimits(max_graph_steps=5_000)).errors
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("5000 steps", errs[0])
        self.assertLess(len(errs[0]), 300)

    def test_a_budget_stop_does_not_hide_the_problems_found_before_it(self):
        q = quest("flag_rules:\n  a: {excludes_flags: [b]}\n  b: {}\n  e: {requires_flags: [a, b]}\n  f: {requires_flags: [e]}\n")
        errs = zone_of({"z/quests/q.md": q}, S.ValidationLimits(max_diagnostics=1)).errors
        self.assertEqual(len(errs), 2, errs)
        self.assertIn("mutually exclusive", errs[0])
        self.assertIn("more than 1 cross-file problems", errs[1])

    def test_every_diagnostic_family_is_bounded_not_just_conflicts(self):
        aliases = ", ".join(f"x{i}" for i in range(5000))
        files = {"z/npcs/a.md": npc("npc-a", "A", extra=f"aliases: [{aliases}]\n"),
                 "z/npcs/b.md": npc("npc-b", "B", extra=f"aliases: [{aliases}]\n"),
                 "z/quests/q.md": quest("flag_rules:\n  go: {}\n")}
        self.assertGreater(sum("identity" in e for e in zone_of(files).errors), 4000)
        errs = zone_of(files, self.LIMITS).errors
        self.assertLessEqual(len(errs), self.LIMITS.max_diagnostics + 1)
        self.assertIn("not listed", errs[-1])
        undeclared = ", ".join(f"u{i}" for i in range(3000))
        files = {"z/npcs/a.md": npc(extra=f"appears_when: {{requires_flags: [{undeclared}]}}\n"),
                 "z/quests/q.md": quest("flag_rules:\n  go: {}\n")}
        errs = zone_of(files, S.ValidationLimits(max_edges=10_000)).errors
        self.assertLessEqual(len(errs), self.LIMITS.max_diagnostics + 1)

    def test_names_that_merely_contain_the_word_circular_do_not_switch_the_analysis_off(self):
        q = quest("flag_rules:\n  a: {excludes_flags: [b], requires_flags: [circular_x]}\n  b: {}\n"
                  "  e: {requires_flags: [a, b]}\n")
        errs = errors({"z/quests/q.md": q})
        self.assertTrue(any("circular_x" in e and "not declared" in e for e in errs), errs)
        self.assertTrue(any("mutually exclusive" in e for e in errs), errs)

    def test_the_defaults_are_the_documented_ones(self):
        limits = S.ValidationLimits()
        self.assertEqual((limits.max_flags, limits.max_edges, limits.max_dependency_edges),
                         (2_000, 20_000, 20_000))
        self.assertEqual((limits.max_graph_steps, limits.max_diagnostics), (1_000_000, 200))


class FlagAnalysisOracleTests(unittest.TestCase):
    """The bit-set analysis against a plain, obviously correct one, on many small random zones."""

    @staticmethod
    def build(spec):
        npcs = [S.Npc(Path(f"{nid}.md"), nid, nid.upper(), "", [], requires,
                      {"daily_routine": {"morning": "x"}, "knowledge_scope": {"knows": ["a"], "does_not_know": ["b"]}})
                for nid, requires in spec["npcs"]]
        quests = []
        for index, (rules, extra) in enumerate(spec["quests"]):
            quests.append(S.Quest(Path(f"q{index}.md"), {}, "", list(dict.fromkeys(list(rules) + extra)), rules))
        zone = S.Zone(Path("z"), Path("."), {}, {}, "", {}, npcs, quests, [])
        zone._primary, zone._extra = [S.Phase("morning", "m", 60, (1.0, 2.0))], []
        return zone

    @staticmethod
    def generate(rng):
        flags = list(dict.fromkeys(f"f{rng.randint(0, 40):02d}" for _ in range(rng.randint(1, 14))))
        npc_ids = [f"npc{i}" for i in range(rng.randint(0, 4))]
        pool = flags + [f"u{rng.randint(0, 3)}" for _ in range(2)]               # a few undeclared names
        npcs = [(nid, rng.sample(pool, rng.randint(0, min(3, len(pool)))) if rng.random() < 0.7 else None)
                for nid in npc_ids]
        quests, owned = [], set()
        for _ in range(rng.randint(1, 3)):
            rules = {}
            for f in flags:
                if f in owned or rng.random() < 0.35:
                    continue
                owned.add(f)
                rule = {}
                if rng.random() < 0.6:
                    rule["requires_flags"] = rng.sample(pool, rng.randint(0, min(3, len(pool))))
                if rng.random() < 0.5:
                    rule["excludes_flags"] = rng.sample(pool, rng.randint(0, min(3, len(pool))))
                if npc_ids and rng.random() < 0.4:
                    rule["npc_present"] = rng.sample(npc_ids, rng.randint(0, len(npc_ids)))
                rules[f] = rule
            quests.append((rules, [f for f in flags if rng.random() < 0.3]))
        return {"npcs": npcs, "quests": quests}

    @staticmethod
    def expected(spec):
        rules = {}
        for quest_rules, _ in spec["quests"]:
            for f, r in quest_rules.items():
                rules.setdefault(f, r)
        npc_req = {nid: requires or [] for nid, requires in spec["npcs"]}
        deps = {f: set(r.get("requires_flags", [])) | {x for i in r.get("npc_present", []) for x in npc_req.get(i, [])}
                for f, r in rules.items()}

        def reach(f):
            seen, stack = set(), list(deps.get(f, ()))
            while stack:
                d = stack.pop()
                if d not in seen:
                    seen.add(d)
                    stack.extend(deps.get(d, ()))
            return seen

        if any(f in reach(f) for f in deps):
            return True, set()
        pairs = {frozenset((a, b)) for a, r in rules.items() for b in r.get("excludes_flags", []) if a != b}
        found = {(f, *sorted(p)) for f in rules for p in pairs if p <= reach(f) | {f}}
        for nid, requires in spec["npcs"]:
            need = set()
            for f in requires or []:
                need |= {f} | reach(f)
            found |= {(f"{nid}.md", *sorted(p)) for p in pairs if p <= need}
        return False, found

    def test_the_analysis_agrees_with_the_plain_one(self):
        rng = random.Random(7)
        rule_re = re.compile(r"flag_rules\.(\S+): prerequisites include mutually exclusive flags '(\S+)' and '(\S+)'")
        npc_re = re.compile(r"npcs/(\S+): appears_when needs mutually exclusive flags '(\S+)' and '(\S+)'")
        saw_cycle = saw_clash = 0
        for _ in range(1500):
            spec = self.generate(rng)
            cyclic, clashes = self.expected(spec)
            for limits in (None, S.ValidationLimits()):
                zone = self.build(spec)
                S.cross_validate(zone, limits)
                got_cycle = any("circular" in e for e in zone.errors)
                got = {m.groups() for e in zone.errors for m in (rule_re.match(e), npc_re.match(e)) if m}
                self.assertEqual(got_cycle, cyclic, (spec, zone.errors))
                self.assertEqual(got, clashes, (spec, zone.errors))
            saw_cycle += cyclic
            saw_clash += bool(clashes)
        self.assertGreater(saw_cycle, 100)
        self.assertGreater(saw_clash, 100)


# --------------------------------------------------------------------------- bounded diagnostics and shared work

BAD_MANIFEST = WP + "".join(f"junk_{i}: 1\n" for i in range(1000))      # 1,000 unknown keys


def zones_pack(count: int, manifest: str = WP, env: str = ENV, extra: dict | None = None) -> dict:
    """Files of a pack with `count` zones that all look for the same world-pack.yaml at the root."""
    files = {"world-pack.yaml": manifest}
    for index in range(count):
        files[f"zones/zone-{index:03d}/environment.yaml"] = env
        for rel, text in (extra or {}).items():
            files[f"zones/zone-{index:03d}/{rel}"] = text
    return files


class BoundedDiagnosticsTests(unittest.TestCase):
    """Diagnostics are bounded where they are produced (unknown keys, one file, one zone)."""

    LIMITS = S.ValidationLimits()

    def test_the_defaults_are_the_documented_ones(self):
        self.assertEqual((self.LIMITS.max_unknown_keys, self.LIMITS.max_file_errors, self.LIMITS.max_zone_errors),
                         (10, 50, 500))
        self.assertEqual((self.LIMITS.yaml_total_nodes, self.LIMITS.yaml_total_bytes, self.LIMITS.yaml_total_docs),
                         (1_000_000, 33_554_432, 20_000))
        self.assertEqual(self.LIMITS.max_report_bytes, 262_144)

    def test_a_mapping_with_a_thousand_unknown_keys_lists_a_few_and_counts_the_rest(self):
        env = ENV + "".join(f"junk_{i}: 1\n" for i in range(1000))
        zone = zone_of({"z/environment.yaml": env}, self.LIMITS)
        self.assertIsInstance(zone.errors, S.Diagnostics)
        listed = [e for e in zone.errors if "unknown key 'junk" in e]
        self.assertEqual(len(listed), self.LIMITS.max_unknown_keys)
        self.assertTrue(any("990 more unknown keys are not listed" in e for e in zone.errors), zone.errors)
        self.assertEqual(len(zone.errors), self.LIMITS.max_unknown_keys + 1)
        self.assertEqual(zone.error_total, 1000)                  # the count is the real one

    def test_the_command_line_keeps_a_plain_list_and_every_message(self):
        env = ENV + "".join(f"junk_{i}: 1\n" for i in range(1000))
        zone = zone_of({"z/environment.yaml": env}, None)
        self.assertIs(type(zone.errors), list)
        self.assertEqual(sum("unknown key" in e for e in zone.errors), 1000)
        self.assertFalse(any("not listed" in e for e in zone.errors))
        self.assertEqual(zone.error_total, 1000)

    def test_one_file_keeps_its_first_errors_and_counts_the_rest(self):
        rules = "".join(f"  r{i:03d}: {{trigger: 5}}\n" for i in range(200))        # one error per rule
        zone = zone_of({"z/quests/q.md": quest("flag_rules:\n" + rules)}, self.LIMITS)
        self.assertEqual(sum("must be text" in e for e in zone.errors), self.LIMITS.max_file_errors)
        self.assertEqual(zone.error_total, 200)
        self.assertTrue(any("quests/q.md: 150 more errors are not listed" in e for e in zone.errors), zone.errors[-2:])
        self.assertEqual(zone.quests, [])

    def test_one_zone_keeps_its_first_errors_and_counts_the_rest(self):
        files = {f"z/npcs/n{i:03d}.md": "no yaml block here\n" for i in range(700)}
        zone = zone_of(files, self.LIMITS)
        self.assertEqual(len(zone.errors), self.LIMITS.max_zone_errors)
        self.assertEqual(zone.error_total, 700)

    def test_a_file_is_rejected_even_when_its_errors_are_no_longer_stored(self):
        """Judging a file by len(errors) would accept it once the list is full; the count decides."""
        files = {f"z/npcs/n{i:03d}.md": "no yaml block here\n" for i in range(520)}
        files["z/quests/q.md"] = quest("flag_rules:\n  r: {trigger: 5}\n")
        files["z/npcs/ok.md"] = npc()                        # a valid card is still accepted
        zone = zone_of(files, self.LIMITS)
        self.assertEqual(zone.quests, [])
        self.assertEqual([n.id for n in zone.npcs], ["npc-a"])
        self.assertEqual(zone.error_total, 521)
        self.assertEqual(len(zone.errors), self.LIMITS.max_zone_errors)

    def test_the_diagnostics_class_counts_everything_and_stores_a_prefix(self):
        d = S.Diagnostics(S.ValidationLimits(max_zone_errors=3, max_file_errors=2))
        for i in range(5):
            d.append(f"a{i}")
        self.assertEqual((list(d), d.total), (["a0", "a1", "a2"], 5))
        d = S.Diagnostics(S.ValidationLimits(max_zone_errors=10, max_file_errors=2))
        with d.file("f.md"):
            for i in range(5):
                d.append(f"e{i}")
        d.append("outside")                                   # a file scope ends with its block
        self.assertEqual(list(d)[:2], ["e0", "e1"])
        self.assertIn("f.md: 3 more errors are not listed", list(d)[2])
        self.assertEqual(list(d)[3:], ["outside"])
        self.assertEqual(d.total, 6)                          # the note stands in for errors that are already counted
        d.skip(4)
        d.note("four more")
        d.replay(["r1"], 9)
        self.assertEqual((d.total, list(d)[-2:]), (19, ["four more", "r1"]))
        self.assertEqual(S._nerr(d), 19)
        self.assertEqual(S._nerr(["a", "b"]), 2)

    def test_the_cross_file_analysis_still_has_its_own_budget_on_top(self):
        zone = zone_of(FlagAnalysisBudgetTests().dense_conflicts(), self.LIMITS)
        self.assertEqual(len(zone.errors), self.LIMITS.max_diagnostics + 1)
        self.assertEqual(zone.error_total, self.LIMITS.max_diagnostics + 1)


class SharedManifestTests(unittest.TestCase):
    """A world-pack.yaml that many zones share is parsed once, and the audit report is built under a cap."""

    LIMITS = S.ValidationLimits()

    def audit(self, files: dict, limits=LIMITS) -> S.AuditReport:
        with TempPack(files, base=False) as root:
            return S.run_audit_report(root, strict=True, limits=limits)

    def test_a_manifest_shared_by_many_zones_is_parsed_once(self):
        parsed = []
        real = S.parse_manifest

        def counting(*args, **kwargs):
            parsed.append(args[0])
            return real(*args, **kwargs)

        with mock.patch.object(S, "parse_manifest", counting):
            report = self.audit(zones_pack(60, BAD_MANIFEST))
        self.assertEqual(len(parsed), 1)
        self.assertEqual((report.zones, report.failed, report.code), (60, 60, 1))
        self.assertEqual(report.errors, 60 * 1000)           # every zone still reports the manifest's problems

    def test_every_zone_block_lists_the_same_bounded_manifest_errors(self):
        report = self.audit(zones_pack(3, BAD_MANIFEST))
        self.assertEqual(report.text.count("## ✗ zones/zone-"), 3)
        self.assertEqual(report.text.count("unknown key 'junk_0'"), 3)
        self.assertEqual(report.text.count("990 more unknown keys are not listed"), 3)
        self.assertEqual(report.text.count("（1000 errors）"), 3)
        self.assertIn("- … 989 more errors are not listed", report.text)

    def test_a_session_parses_each_manifest_once_and_hands_out_the_same_data(self):
        with TempPack(zones_pack(2, BAD_MANIFEST), base=False) as root:
            session = S.ValidationSession(self.LIMITS)
            a = S.load_zone(root / "zones/zone-000", root, self.LIMITS, session)
            b = S.load_zone(root / "zones/zone-001", root, self.LIMITS, session)
            self.assertEqual(session.parsed_manifests, 1)
            self.assertIs(a.world, b.world)
            self.assertEqual((a.error_total, b.error_total), (1000, 1000))
            self.assertEqual(session.meter.docs, 3)          # the manifest once, then each environment.yaml

    def test_the_report_stays_under_its_byte_cap_and_the_counters_stay_exact(self):
        limits = S.ValidationLimits(max_report_bytes=16_384)
        report = self.audit(zones_pack(120, BAD_MANIFEST), limits)
        self.assertTrue(report.truncated)
        self.assertLessEqual(len(report.text.encode("utf-8")), limits.max_report_bytes)
        self.assertEqual((report.zones, report.failed, report.errors, report.code), (120, 120, 120_000, 1))
        self.assertIn("120 blocks with problems and 120000 errors were found in all", report.text.splitlines()[-1])
        self.assertTrue(report.text.startswith("# World-pack validation"))

    def test_an_invalid_shared_manifest_across_many_zones_stays_bounded(self):
        """The reproduction: it used to cost memory and time proportional to zones x keys."""
        with TempPack(zones_pack(300, BAD_MANIFEST), base=False) as root:
            tracemalloc.start()
            started = time.perf_counter()
            try:
                report = S.run_audit_report(root, strict=True, max_zones=500, limits=self.LIMITS)
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
            took = time.perf_counter() - started
        self.assertLess(peak, 16 * 1024 * 1024, f"peak {peak / 1e6:.1f} MB")
        self.assertLess(took, 30.0, f"{took:.1f}s")
        self.assertLessEqual(len(report.text.encode("utf-8")), self.LIMITS.max_report_bytes)
        self.assertEqual((report.zones, report.failed, report.errors), (300, 300, 300_000))

    def test_the_command_line_report_is_what_loading_zone_by_zone_would_print(self):
        """Sharing the manifest must not change a byte of what the command line prints."""
        files = zones_pack(4, WP + "junk: 1\nother: 2\n")
        files["zones/zone-001/environment.yaml"] = "x: 1\n"
        with TempPack(files, base=False) as root:
            text, code = S.run_audit(root, strict=True)
            lines = ["# World-pack validation", "",
                     "Every zone must match the Seed formats exactly (kernel/runtime/README.md). "
                     "Zones with errors refuse to run.", ""]
            for d in S.find_zone_dirs(root):
                errs = S.load_zone(d, boundary=root).errors             # no session: every zone parses on its own
                label = d.relative_to(root).as_posix()
                lines += ([f"## ✗ {label}（{len(errs)} errors）"] + [f"- {e}" for e in errs]) if errs else [f"## ✓ {label}"]
                lines.append("")
            self.assertEqual(text, "\n".join(lines).rstrip())
        self.assertEqual(code, 1)
        self.assertEqual(text.count("unknown key 'junk'"), 4)

    def test_run_audit_is_still_a_text_and_a_status(self):
        with TempPack(zones_pack(1), base=False) as root:
            result = S.run_audit(root, strict=True, limits=self.LIMITS)
        self.assertIsInstance(result, tuple)
        self.assertEqual((len(result), result[1]), (2, 0))


class AggregateYamlBudgetTests(unittest.TestCase):
    """All the YAML one validation (or one audit) parses draws on one budget."""

    LIMITS = S.ValidationLimits()

    @staticmethod
    def nodes_of(text: str) -> int:
        meter = S.YamlMeter(S.ValidationLimits())
        S.load_yaml(text, S.ValidationLimits(), meter)
        return meter.nodes

    def test_the_budget_ends_the_validation_and_is_not_one_files_yaml_error(self):
        self.assertFalse(issubclass(S.YamlBudgetSpent, (S.yaml.YAMLError, ValueError, LookupError)))
        for field, text in (("yaml_total_docs", "a: 1"), ("yaml_total_bytes", "a: 12345"),
                            ("yaml_total_nodes", "a: [1, 2, 3]")):
            with self.subTest(field):
                limits = S.ValidationLimits(**{field: 8 if field == "yaml_total_bytes" else 2})
                meter = S.YamlMeter(limits)
                with self.assertRaises(S.YamlBudgetSpent) as caught:
                    for _ in range(3):
                        S.load_yaml(text, S.ValidationLimits(), meter)
                self.assertIn(field.replace("yaml_total_", ""), str(caught.exception).replace("documents", "docs"))

    def test_an_audit_stops_when_the_shared_budget_is_spent(self):
        env_nodes, wp_nodes = self.nodes_of(ENV), self.nodes_of(WP)
        limits = S.ValidationLimits(yaml_total_nodes=wp_nodes + 5 * env_nodes)
        loaded = []
        real = S.load_zone

        def counting(path, *args, **kwargs):
            loaded.append(path.name)
            return real(path, *args, **kwargs)

        with TempPack(zones_pack(12), base=False) as root, mock.patch.object(S, "load_zone", counting):
            report = S.run_audit_report(root, strict=True, limits=limits)
        self.assertEqual(loaded, [f"zone-{i:03d}" for i in range(6)])         # the sixth is where it ran out
        self.assertTrue(report.stopped)
        self.assertEqual((report.zones, report.failed, report.code), (12, 2, 1))
        self.assertIn("## ✓ zones/zone-004", report.text)
        self.assertIn("## ✗ zones/zone-005（1 errors）", report.text)
        self.assertIn("more than ", report.text)
        self.assertIn("## ✗ audit stopped\n- the YAML work of this audit passed its budget; 6 more zones were not validated",
                      report.text)

    def test_one_zone_is_bounded_by_the_same_budget(self):
        files = {f"z/quests/q{i}.md": quest(f"quest_id: q{i}\n") for i in range(8)}
        zone = zone_of(files, S.ValidationLimits(yaml_total_docs=4))
        self.assertTrue(zone.stopped)
        self.assertEqual(len(zone.errors), 1, zone.errors)
        self.assertIn("more than 4 documents", zone.errors[0])
        self.assertFalse(zone_of(files, self.LIMITS).stopped)
        self.assertFalse(zone_of(files, None).stopped)

    def test_a_stopped_zone_skips_the_cross_file_analysis(self):
        flags = quest("flag_rules:\n  a: {requires_flags: [missing]}\n")
        zone = zone_of({"z/quests/q.md": flags}, S.ValidationLimits(yaml_total_docs=2))
        self.assertTrue(zone.stopped)
        self.assertFalse(any("not declared" in e for e in zone.errors), zone.errors)

    def test_the_command_line_has_no_aggregate_budget(self):
        files = {f"z/quests/q{i}.md": quest(f"quest_id: q{i}\n") for i in range(30)}
        self.assertFalse(zone_of(files, None).stopped)


class UnknownKeyRenderingTests(unittest.TestCase):
    """A YAML key is rendered with _short_repr and in bounded number, never with str().

    Only the command line's loader can hand such a key over: the guarded one refuses the number itself.
    """

    HUGE = "0x" + "f" * 5000          # an integer of 20,000 bits: hexadecimal has no digit limit, str() does

    def test_the_premise_str_of_such_a_key_raises(self):
        key = next(iter(S.load_yaml(f"? {self.HUGE}\n: 1\n")))
        with self.assertRaises(ValueError):
            str(key)
        self.assertEqual(S._short_repr(key), "<int>")

    def test_a_huge_integer_key_in_a_phase_mapping_is_a_file_error(self):
        env = ENV + ("cycles:\n  - id: day\n    phases:\n      - id: dawn\n        duration_min: 10\n"
                     f"        temp_c_range: [1, 2]\n        ? {self.HUGE}\n        : 1\n")
        self.assertEqual(zone_of({"z/environment.yaml": env}).errors,
                         ["environment.yaml: cycles[0].phases[0]: unknown keys [<int>]"])

    def test_a_huge_integer_key_in_a_quest_rule_mapping_is_a_file_error(self):
        front = f"quest_id: q\nflag_rules:\n  go:\n    ? {self.HUGE}\n    : 1\n"
        self.assertEqual(zone_of({"z/quests/q.md": quest(front)}).errors,
                         ["quests/q.md flag_rules.go: unknown keys [<int>]"])

    def test_a_huge_key_in_a_flag_rule_name_and_in_a_manifest_is_a_file_error_too(self):
        zone = zone_of({"z/quests/q.md": quest(f"quest_id: q\nflag_rules:\n  ? {self.HUGE}\n  : {{}}\n")})
        self.assertEqual(zone.errors, ["quests/q.md flag_rules: invalid flag name <int>"])
        zone = zone_of({"world-pack.yaml": WP + f"? {self.HUGE}\n: 1\n"})
        self.assertEqual(zone.errors, ["world-pack.yaml: unknown key <int>"])

    def test_an_audit_reports_it_instead_of_raising(self):
        files = zones_pack(1, env=ENV + f"cycles:\n  - id: d\n    phases:\n      - id: a\n        duration_min: 1\n"
                                        f"        temp_c_range: [1, 2]\n        ? {self.HUGE}\n        : 1\n")
        with TempPack(files, base=False) as root:
            report = S.run_audit_report(root, strict=True)
        self.assertEqual((report.failed, report.code), (1, 1))
        self.assertIn("unknown keys [<int>]", report.text)

    def test_only_a_few_keys_are_rendered_whatever_the_mapping_holds(self):
        errors = []
        S._unknown({f"k{i}": 1 for i in range(5000)}, set(), "x", errors)
        self.assertEqual(len(errors), 1)
        self.assertIn("… and 4990 more", errors[0])
        self.assertEqual(errors[0].count("'k"), S.MAX_LISTED_ITEMS)
        self.assertLess(len(errors[0]), 400)
        errors = []
        S._unknown({"b": 1, "a": 2, "ok": 3}, {"ok"}, "x", errors)
        self.assertEqual(errors, ["x: unknown keys ['a', 'b']"])       # the text the command line always printed

    def test_every_collection_in_a_message_is_listed_in_bounded_number(self):
        self.assertEqual(S._list_text(["a", "b"]), "['a', 'b']")
        self.assertEqual(S._list_text(range(3), limit=2), "[0, 1, … and 1 more]")
        self.assertLess(len(S._list_text(["w" * 5000] * 100)), 10 * 210)
        routine = "".join(f"      k{i}: x\n" for i in range(300))
        card = ("```yaml\nnpc_id: npc-a\nname: A\npersona:\n  speech_style: s\n  knowledge_scope:\n    knows: [x]\n"
                "    does_not_know: [y]\n  daily_routine:\n" + routine + "```\n")
        errs = errors({"z/npcs/a.md": card})
        message = next(e for e in errs if "daily_routine keys" in e)
        self.assertIn("… and 290 more", message)
        self.assertLess(len(message), 400)


if __name__ == "__main__":
    unittest.main()
