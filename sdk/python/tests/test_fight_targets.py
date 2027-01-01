"""A name is resolved before checking whether a fight is possible."""

import unittest

from test_fights import CRAB, CRABS, FightCase
from test_shared_world import PLAIN, scene, script
from theseed.session import Session, fighting
from theseed.world import World


class FightTargets(FightCase):
    def test_names_that_read_alike_cannot_choose_by_pack_order(self):
        for a, b in (("山猫", "山貓"), ("长枪", "长槍")):
            self.foes({**CRABS, "foes": [{**CRAB, "name": a, "aliases": []},
                       {**CRAB, "id": "second", "name": "野狼", "aliases": [b], "wins": None}]}, load=False)
            self.assertIn("is what another foe is called too", self.errors())

    def test_joined_names_must_identify_one_foe(self):
        small = {**CRAB, "name": "領頭的雁", "aliases": ["大雁"]}
        big = {**CRAB, "name": "野狼", "id": "wolf", "aliases": [], "wins": None}
        self.foes({**CRABS, "foes": [small, big]})
        world = self.alone().world
        self.assertIsNone(fighting.begins(world, "我攻擊大雁和領頭的雁。"))
        for line in ("我攻擊大雁和野狼", "我拒絕攻擊大雁和領頭的雁", "攻擊大雁，攻擊野狼"):
            self.assertIsNone(fighting.begins(world, line), line)

    def test_a_tag_cannot_hide_a_second_target(self):
        other = {**CRAB, "name": "Wolf", "id": "wolf", "aliases": [], "wins": None}
        self.foes({**CRABS, "foes": [CRAB, other]})
        session = self.alone()
        session.fight_written = "none"
        line = "攻擊石蟹 #Wolf"
        self.assertIsNone(fighting.begins(session.world, line))
        session.act("攻擊石蟹")
        self.assertIsNone(fighting.in_fight(session.world, line)[0])

    def test_longer_name_wins_even_if_absent_or_hidden(self):
        for short, long, alias in (("Rat", "Red Rat", "Big Rat"), ("石蟹", "石蟹王", "大石蟹")):
            for condition, visible in (({}, True), ({"phases": ["night"]}, False), ({"requires_flags": ["lantern_lit"]}, False)):
                small = {**CRAB, "name": short, "aliases": []}
                big = {**CRAB, "name": long, "id": "king", "aliases": [alias], "wins": None, **condition}
                self.foes({**CRABS, "foes": [small, big]})
                model = script(*PLAIN, PLAIN[0], scene("港口傳來浪聲，石階上落了幾滴水。"))
                session = Session(World(self.zones["zone-a"]), model)
                session.fight_seed = lambda: 11
                session.fight_written = "none"
                world = session.world
                for name in (long, alias):
                    with self.subTest(name=name, condition=condition):
                        line = "攻擊" + name
                        begun = fighting.begins(world, line)
                        self.assertEqual(begun and begun[0].id, "king" if visible else None)
                        self.assertEqual(fighting.named_here(world, line), long if visible else None)
                        world.last_reply = name + "在旁邊。"
                        sole = fighting.begins(world, "攻擊牠")
                        self.assertIsNone(sole)
                        if not visible:
                            before = len(model.calls)
                            result = session.act(line)
                            self.assertTrue(result.committed, result.notes)
                            self.assertIsNone(result.fight)
                            self.assertEqual(len(model.calls) - before, 2)
                            self.assertIsNone(world.fighting())
                self.assertTrue(session.act("攻擊" + short).committed)
                with self.subTest(short=short, condition=condition):
                    self.assertFalse(session.act("攻擊" + long).committed)
                    self.assertEqual(world.fight["round"], 1)
                    self.assertTrue(session.act("攻擊" + short).committed)


if __name__ == "__main__":
    unittest.main()
