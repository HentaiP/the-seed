"""Names used by offers and by stored drink receipts."""
import unittest

from test_bag_fights import GEAR, GearCase, LEFT, OIL
from theseed.world.bag import check_bag


class BagReadings(GearCase):
    def test_exact_offer_beats_the_shared_item(self):
        offers = [{**OIL, "id": f"oil{i}", "name": f"買燈油{i}瓶", "gets": {"oil": i}} for i in range(1, 18)]
        self.stock_up(trades=[*offers, LEFT], items={**GEAR, "oil": {**GEAR["oil"], "most": 20}})
        self.assertEqual(self.session().told_trades("我要買燈油17瓶")[0].id, "oil17")

    def test_drink_receipt_is_readable_before_play(self):
        for invalid in ("bad", ":id", "1:", "1", "-1:x", "9"*5000+":id"):
            with self.subTest(length=len(invalid)), self.assertRaises(ValueError):
                check_bag({"money": 0, "items": {}, "once": ["*/drunk:" + invalid]})
        check_bag({"money": 0, "items": {}, "once": ["*/drunk:123:abc"]})


if __name__ == "__main__":
    unittest.main()
