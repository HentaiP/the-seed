#!/usr/bin/env python3
"""The play API (RFC-0004) after its seventh review: names are told apart by one rule, an address is one address however
a dual-stack socket writes it, what waits for the work under way waits for all of it, a write that fails leaves the memory
as the disk is, and nothing that failed once holds up what comes after it.

    python server/seed-server/tests/test_play_round7.py
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_play  # noqa: E402,F401 - its SignInTests by the module, so they are not collected again here
from test_play import PlayCase, header  # noqa: E402
from theseed_server import play as play_module  # noqa: E402
from theseed_server.play_http import client_address, trusted_peer  # noqa: E402

# --------------------------------------------------------------------------- one address, however it is written


class MappedAddressTests(PlayCase):
    """A socket that takes IPv4 and IPv6 alike says an IPv4 peer as `::ffff:a.b.c.d`: the same address."""

    def test_a_proxy_is_known_however_the_socket_writes_its_address(self):
        for peer in ("127.0.0.1", "::ffff:127.0.0.1", "::ffff:7f00:1", " ::FFFF:127.0.0.1 "):
            for listed in ("127.0.0.1", "::ffff:127.0.0.1"):
                with self.subTest(peer=peer, listed=listed):
                    self.assertTrue(trusted_peer(peer, (listed,)))
                    self.assertEqual(client_address(peer, ["9.9.9.9, 1.2.3.4"], (listed,)), "1.2.3.4")
        for peer in ("::ffff:127.0.0.2", "::1", "::7f00:1", "nonsense", ""):
            with self.subTest(peer=peer):
                self.assertFalse(trusted_peer(peer, ("127.0.0.1",)))
                self.assertEqual(client_address(peer, ["1.2.3.4"], ("127.0.0.1",)), peer)

    def test_a_hop_is_read_the_same_way(self):
        trusted = ("127.0.0.1", "10.0.0.7")
        self.assertEqual(client_address("127.0.0.1", ["1.2.3.4, ::ffff:10.0.0.7"], trusted), "1.2.3.4")
        self.assertEqual(client_address("127.0.0.1", ["::ffff:1.2.3.4"], trusted), "1.2.3.4")
        self.assertEqual(client_address("127.0.0.1", ["2001:db8::1"], trusted), "2001:db8::1")

    def test_players_behind_one_proxy_do_not_share_one_address(self):
        self.start()
        real = self.app.play_routes.address_of
        seen = []

        def mapped(h):
            h.client_address = ("::ffff:127.0.0.1", *h.client_address[1:])      # as a socket of both kinds has it
            seen.append(real(h))
            return seen[-1]
        self.app.play_routes.address_of = mapped
        for client in ("1.2.3.4", "5.6.7.8"):
            status, got, _, _ = self.call("GET", "/play/v1/auth/login", headers={"X-Forwarded-For": client})
            self.assertEqual((status, header(got, "location") is not None), (302, True))
        self.assertEqual(set(seen), {"1.2.3.4", "5.6.7.8"})
        self.assertEqual({held["address"] for held in self.service.pending.values()}, {"1.2.3.4", "5.6.7.8"})
        self.assertNotIn("X-Forwarded-For", self.log.getvalue())
        self.assertEqual(play_module.rate_key("::ffff:1.2.3.4"), play_module.rate_key("1.2.3.4"))


if __name__ == "__main__":
    unittest.main()
