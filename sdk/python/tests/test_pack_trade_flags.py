"""A pack trade reads shared flags even in their owner's zone."""

import unittest

from test_bag import EAT, BagCase
from theseed.pack import audit


class PackTradeFlags(BagCase):
    def test_trade_only_in_the_owner_zone_still_needs_a_shared_flag(self):
        for key in ("requires_flags", "until_flags"):
            for flag, code in (("lantern_lit", 1), ("keepsake_received", 0)):
                with self.subTest(key=key, flag=flag):
                    self.everywhere({**EAT, "zones": ["zone-a"], key: ["zone-a/" + flag]})
                    report = audit(self.pack, strict=True)
                    self.assertEqual(report.code, code, report.text)
                    if code:
                        self.assertIn("zone-a/" + flag, report.text)
                        self.assertIn("shared_flags", report.text)


if __name__ == "__main__":
    unittest.main()
