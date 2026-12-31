#!/usr/bin/env python3
"""The play API's consent to data collection (RFC-0004 §2.18): off by default and then nothing changes (`/me` holds no
`consent`, `PUT /play/v1/me/consent` is no route); on, each player is asked, their last answer and its time are kept
per notice version, an answer to an older version is asked again, a withdrawal is `false` sent again (and noted in the
erasure log, so a rollback declines it again), and the operators' read-only list names only those who said yes to the
current notice. The settings' checks, the CSRF and Origin checks of the PUT, and answers sent at once.

    python server/seed-server/tests/test_play_consent.py
"""

from __future__ import annotations

import json
import sys
import threading
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_play  # noqa: E402,F401 - its tests by the module, so they are not collected again here
from test_play import ORIGIN, PlayCase, header  # noqa: E402

from theseed_server.play import CONSENT_CHANGES_PER_MINUTE  # noqa: E402
from theseed_server.play_store import StoreError  # noqa: E402
from theseed_server.settings import (CONSENT_NOTICE_MAX, CONSENT_QUESTION_MAX, DEFAULT_CONSENT_NOTICE,  # noqa: E402
                                     DEFAULT_CONSENT_QUESTION, PlayConsent, PlaySettings, play_from_config)

CONSENT = "/play/v1/me/consent"
QUESTION = "營運者可以用你的遊戲資料改善這個世界嗎？"
NOTICE = "保存：行動與敘事。\n用途：改善世界。\n刪除：向客服提出。"


def on(**kw) -> PlayConsent:
    return PlayConsent(**dict({"enabled": True, "question": QUESTION, "notice": NOTICE}, **kw))


class ConsentCase(PlayCase):
    def put(self, client, collect, *, origin=True, csrf=True, headers=None, body=None):
        sent = {}
        if origin:
            sent["Origin"] = ORIGIN
        if csrf:
            sent["X-Seed-CSRF"] = client.csrf
        sent.update(headers or {})
        return client.call("PUT", CONSENT, {"collect": collect} if body is None else body, headers=sent)

    def consent_of(self, client):
        status, _, _, body = client.call("GET", "/play/v1/me")
        self.assertEqual(status, 200, body)
        return body["me"].get("consent", "absent")

    def stored(self) -> dict:
        return json.loads((self.base / "data" / "play" / "players.json").read_text("utf-8"))["players"]


class KeptTests(ConsentCase):
    def test_what_the_notice_says_stays_after_a_deletion_and_a_reset(self):
        """The world's private events say which player acted where: neither a deletion nor a reset takes them out, and they hold
        nothing the player wrote."""
        self.start()
        a = self.player("1001", "阿石")
        self.assertEqual(self.play_turn(a, "#look 我把黃玉石藏在樹下。")["status"], "committed")

        def events():
            world = json.loads((self.base / "data" / "play" / "world" / "world.json").read_text("utf-8"))
            return [e for e in world["events"] if e.get("actor") == a.player_id]
        before = events()
        self.assertEqual([(e["kind"], bool(e["zone"])) for e in before], [("turn", True)])
        self.assertNotIn("黃玉石", json.dumps(before, ensure_ascii=False))
        self.service.delete_actions(a.player_id)
        self.assertEqual(events(), before)
        self.service.reset_character(a.player_id)
        self.assertEqual(events(), before)
        self.assertIn(a.player_id, self.stored())


# --------------------------------------------------------------------------- the settings


class ConsentSettingsTests(unittest.TestCase):
    def test_off_by_default_with_a_neutral_question_and_notice_that_pass_their_own_checks(self):
        consent = PlaySettings().consent
        self.assertEqual((consent.enabled, consent.version), (False, 1))
        self.assertEqual((consent.question, consent.notice), (DEFAULT_CONSENT_QUESTION, None))
        PlaySettings(consent=PlayConsent(enabled=True)).check()
        self.assertLessEqual(len(DEFAULT_CONSENT_QUESTION), CONSENT_QUESTION_MAX)
        self.assertLessEqual(len(DEFAULT_CONSENT_NOTICE), CONSENT_NOTICE_MAX)

    def test_the_default_notice_says_what_is_kept_whatever_the_answer_and_for_how_long(self):
        """The days are what the deployment keeps, not what it would by default."""
        for given, days in (({}, (30, 30, 400)), ({"action_retention_days": 90, "support_retention_days": 7, "usage_retention_days": 30}, (90, 7, 30))):
            play = play_from_config({"consent": {"enabled": True}, **given})
            for said in ("行動和敘事：%d 天" % days[0], "客服對話：%d 天" % days[1], "模型用量：%d 天" % days[2],
                         "不論是否同意，遊戲都會把你的行動和前面的內容交給模型處理", "仍可能看得出是誰", "刪除後仍會保留：\n・模型用量", "你在哪一區行動過（不含你說的話）",
                         "備份：依營運者的備份保存期保存，到期輪替後才消失；要求刪除不涵蓋備份"):
                self.assertIn(said, play.consent_notice())
        self.assertEqual(play_from_config({"action_retention_days": 90, "consent": {"notice": "自己的 {actions}"}}).consent_notice(), "自己的 {actions}")

    def test_the_configuration_sets_each_key_normalised_and_refuses_any_other(self):
        got = play_from_config({"consent": {"enabled": True, "question": "  可以嗎？ ", "notice": "第一行\r\n第二行\n",
                                            "version": 3}}).check().consent
        self.assertEqual(got, PlayConsent(True, "可以嗎？", "第一行\n第二行", 3))
        self.assertEqual(play_from_config({"consent": {"notice": ""}}).check().consent.notice, "")
        for bad in ({"consent": {"enabled": "yes"}}, {"consent": {"version": 1.5}}, {"consent": {"version": True}},
                    {"consent": {"question": 1}}, {"consent": {"unknown": 1}}, {"consent": []}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                play_from_config(bad).check()

    def test_the_question_and_notice_are_plain_text_within_their_lengths_and_the_version_is_from_1(self):
        bad = [{"question": ""}, {"question": "   "}, {"question": "一" * (CONSENT_QUESTION_MAX + 1)},
               {"question": "兩\n行"}, {"question": "鈴\x07"}, {"question": "隱\u202e藏"},
               {"notice": "一" * (CONSENT_NOTICE_MAX + 1)}, {"notice": "定位\t字元"}, {"notice": "零寬\u200b"},
               {"version": 0}, {"version": -1}, {"version": 1_000_001}]
        for values in bad:
            with self.subTest(values=values), self.assertRaises(ValueError):
                play_from_config({"consent": values}).check()
        good = [{"question": "一" * CONSENT_QUESTION_MAX}, {"notice": "一" * CONSENT_NOTICE_MAX},
                {"notice": "多\n行\n說明"}, {"version": 1_000_000}]
        for values in good:
            with self.subTest(values=values):
                play_from_config({"consent": values}).check()


# --------------------------------------------------------------------------- off


class ConsentOffTests(ConsentCase):
    def test_off_me_has_no_consent_the_route_is_none_and_nobody_is_listed(self):
        self.start()
        a = self.player("1001", "阿石")
        self.assertEqual(self.consent_of(a), "absent")
        self.assert_error(self.put(a, True), 404, "not_found")
        self.assert_error(a.call("GET", CONSENT), 404, "not_found")             # never 405: nothing says it is there
        for path in (CONSENT, "/play/v1/nothing", "/play/v1/turns"):            # as on, and as any path: no route or one
            status, got, _, _ = self.call("OPTIONS", path)
            self.assertEqual((status, header(got, "allow")), (405, "GET, POST, PUT, DELETE"))
        self.assertNotIn("consent", self.stored()[a.player_id])
        self.assertEqual(self.service.consenting_players(), {"enabled": False, "version": 1, "players": []})

    def test_answers_kept_while_off_list_nobody_and_count_again_once_on(self):
        self.start(consent=on())
        a = self.player("1001", "阿石")
        self.assertEqual(self.put(a, True)[0], 200)
        self.restart(consent=PlayConsent())
        self.assertEqual(self.service.consenting_players()["players"], [])
        self.assertEqual(self.stored()[a.player_id]["consent"]["collect"], True)
        self.restart(consent=on())
        self.assertEqual(self.service.consenting_players()["players"], [a.player_id])


# --------------------------------------------------------------------------- on


class ConsentOnTests(ConsentCase):
    play_overrides = {"consent": on()}

    def test_a_new_player_is_unanswered_with_the_deployments_question_and_notice(self):
        self.start()
        a = self.player("1001", "阿石")
        self.assertEqual(self.consent_of(a), {"state": "unanswered", "version": None, "current_version": 1,
                                              "question": QUESTION, "notice": NOTICE})
        self.assertNotIn("consent", self.stored()[a.player_id])                # unanswered: nothing written
        self.assertEqual(self.service.consenting_players()["players"], [])

    def test_yes_is_granted_no_is_declined_each_kept_with_its_version_and_time_and_returned_as_me(self):
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        status, _, _, body = self.put(a, True)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["me"]["consent"]["state"], "granted")
        self.assertEqual(body["me"]["character"]["name"], "阿石")             # the whole /me
        self.clock[0] += 5
        self.assertEqual(self.put(b, False)[3]["me"]["consent"]["state"], "declined")
        stored = self.stored()
        self.assertEqual(stored[a.player_id]["consent"], {"collect": True, "version": 1, "at": self.clock[0] - 5})
        self.assertEqual(stored[b.player_id]["consent"], {"collect": False, "version": 1, "at": self.clock[0]})
        self.assertEqual(self.service.consenting_players(), {"enabled": True, "version": 1,
                                                             "players": [a.player_id]})
        self.restart()                                                         # read back from players.json
        self.assertEqual(self.consent_of(self.login("1001"))["state"], "granted")
        self.assertEqual(self.consent_of(self.login("1002"))["state"], "declined")

    def test_a_withdrawal_is_no_sent_again_the_last_answer_and_its_time_kept(self):
        self.start()
        a = self.player("1001", "阿石")
        self.put(a, True)
        self.clock[0] += 60
        self.assertEqual(self.put(a, False)[3]["me"]["consent"]["state"], "declined")
        self.assertEqual(self.stored()[a.player_id]["consent"], {"collect": False, "version": 1, "at": self.clock[0]})
        self.assertEqual(self.service.consenting_players()["players"], [])
        self.clock[0] += 60
        self.assertEqual(self.put(a, True)[3]["me"]["consent"]["state"], "granted")       # and yes again
        self.assertEqual(self.service.consenting_players()["players"], [a.player_id])

    def test_an_answer_to_an_older_notice_is_asked_again_and_counts_for_nothing(self):
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.put(a, True)
        self.put(b, False)
        self.restart(consent=on(version=2, notice=NOTICE + "\n新增：語音。"))
        a, b = self.login("1001"), self.login("1002")
        for client in (a, b):
            consent = self.consent_of(client)
            self.assertEqual((consent["state"], consent["version"], consent["current_version"]), ("unanswered", 1, 2))
        self.assertEqual(self.service.consenting_players(), {"enabled": True, "version": 2, "players": []})
        self.assertEqual(self.put(a, True)[3]["me"]["consent"], {
            "state": "granted", "version": 2, "current_version": 2, "question": QUESTION,
            "notice": NOTICE + "\n新增：語音。"})
        self.assertEqual(self.service.consenting_players()["players"], [a.player_id])
        self.restart(consent=on(version=1))                    # a version put back: an answer to v2 is not to v1
        self.assertEqual(self.consent_of(self.login("1001"))["state"], "unanswered")

    def test_an_answer_says_which_notice_was_read_and_one_to_another_is_none(self):
        """A page left open over a change of the notice: its yes was to the words before it, so nothing of it is kept, nor
        noted, nor counted, whether it gives or withdraws. An answer that says no version is taken as ever."""
        log = self.base / "outside" / "erasures.jsonl"
        log.parent.mkdir()
        self.start(erasure_log=str(log))
        a = self.player("1001", "阿石")
        self.assertEqual(self.put(a, None, body={"collect": True, "version": 1})[0], 200)
        self.restart(erasure_log=str(log), consent=on(version=2, notice=NOTICE + "\n新增：語音。"))
        before = (self.base / "data" / "play" / "players.json").read_bytes()
        for version in (1, 3):
            for collect in (True, False):
                for _ in range(CONSENT_CHANGES_PER_MINUTE):
                    self.assert_error(self.put(a, None, body={"collect": collect, "version": version}), 409, "consent_changed")
        self.assertEqual((self.base / "data" / "play" / "players.json").read_bytes(), before)
        self.assertFalse(log.exists())
        self.assertEqual(self.service.consenting_players()["players"], [])
        self.assertEqual(self.consent_of(a)["state"], "unanswered")                   # what the page reads next asks anew
        for body, state in (({"collect": True, "version": 2}, "granted"), ({"collect": False, "version": 2}, "declined"),
                            ({"collect": True}, "granted")):
            status, _, _, told = self.put(a, None, body=body)
            self.assertEqual((status, told["me"]["consent"]["state"], told["me"]["consent"]["version"]), (200, state, 2))

    def test_a_version_that_is_none_is_a_bad_request(self):
        self.start()
        a = self.player("1001", "阿石")
        for version in (None, "1", 1.0, True, 0, -1, [1]):
            with self.subTest(version=version):
                self.assert_error(self.put(a, None, body={"collect": True, "version": version}), 400, "bad_request")
        self.assertNotIn("consent", self.stored()[a.player_id])

    def test_the_body_is_one_boolean_and_nothing_else(self):
        self.start()
        a = self.player("1001", "阿石")
        for body in ({"collect": "true"}, {"collect": 1}, {"collect": None}, {}, {"collect": True, "extra": 1}):
            with self.subTest(body=body):
                self.assert_error(self.put(a, None, body=body), 400, "bad_request")
        self.assert_error(a.call("PUT", CONSENT, raw=b'{"collect": true}',
                                 headers={"Origin": ORIGIN, "X-Seed-CSRF": a.csrf}), 415, "unsupported_media_type")
        status, got, _, _ = a.call("GET", CONSENT)
        self.assertEqual((status, header(got, "allow")), (405, "PUT"))
        self.assertNotIn("consent", self.stored()[a.player_id])

    def test_it_needs_a_session_and_a_character(self):
        self.start()
        status, _, _, body = self.call("PUT", CONSENT, {"collect": True}, headers={"Origin": ORIGIN})
        self.assertEqual((status, body["error"]["code"]), (401, "unauthenticated"))
        a = self.login("1001")
        self.assert_error(self.put(a, True), 404, "no_character")
        self.assertNotIn("consent", self.stored()[a.player_id])
        status, got, _, _ = self.call("OPTIONS", CONSENT)                        # no credentials, and nothing told of the setting
        self.assertEqual((status, header(got, "allow")), (405, "GET, POST, PUT, DELETE"))

    def test_a_consent_is_withdrawn_or_refused_without_a_character_too(self):
        """It is the player's, not their character's: after a reset, before another character, and before the first."""
        self.start()
        a = self.player("1001", "阿石")
        self.assertEqual(self.put(a, True)[0], 200)
        self.service.reset_character(a.player_id)
        self.assertEqual(self.service.consenting_players()["players"], [a.player_id])      # (a reset takes none back)
        status, _, _, body = self.put(a, False)
        self.assertEqual((status, set(body), body["me"], body["consent"]["state"]), (200, {"me", "consent"}, None, "declined"))
        self.assertEqual(self.service.consenting_players()["players"], [])
        self.assert_error(self.put(a, True), 404, "no_character")
        self.assertEqual(self.stored()[a.player_id]["consent"]["collect"], False)
        b = self.login("1002")
        self.assertEqual((self.put(b, False)[0], self.stored()[b.player_id]["consent"]["collect"]), (200, False))
        self.assertEqual(b.call("POST", "/play/v1/character", {"name": "小滿"})[0], 201)
        self.assertEqual(self.consent_of(b)["state"], "declined")

    def test_without_origin_or_csrf_or_from_another_origin_nothing_is_recorded(self):
        self.start()
        a = self.player("1001", "阿石")
        other = self.login("1002")
        self.assert_error(self.put(a, True, origin=False), 403, "csrf_failed")
        self.assert_error(self.put(a, True, csrf=False), 403, "csrf_failed")
        self.assert_error(self.put(a, True, csrf=False, headers={"X-Seed-CSRF": other.csrf}), 403, "csrf_failed")
        status, _, payload, _ = self.put(a, True, origin=False, headers={"Origin": "https://evil.test"})
        self.assertEqual((status, payload), (403, b"403 requests from this origin are not allowed\n"))
        self.assertNotIn("consent", self.stored()[a.player_id])
        self.assertEqual(self.consent_of(a)["state"], "unanswered")

    def test_answers_a_minute_are_capped_whatever_the_rate_limits_say(self):
        from theseed_server.play import CONSENT_CHANGES_PER_MINUTE
        self.start()
        a = self.player("1001", "阿石")
        for i in range(CONSENT_CHANGES_PER_MINUTE):
            self.assertEqual(self.put(a, i % 2 == 0)[0], 200)
        status, got, _, body = self.put(a, True)
        self.assertEqual((status, body["error"]["code"]), (429, "rate_limited"))
        self.assertTrue(header(got, "retry-after"))
        self.clock[0] += 61
        self.assertEqual(self.put(a, True)[0], 200)

    def test_answers_sent_at_once_leave_players_json_whole_and_the_last_answer_kept(self):
        self.start()
        clients = [self.player(f"10{i:02d}", name) for i, name in enumerate(("阿石", "小滿", "阿木", "小禾"))]
        answers = {c.player_id: [] for c in clients}
        failures = []
        start = threading.Barrier(len(clients) * 2)

        def answer(client, values):
            start.wait(10)
            for value in values:
                status, _, _, body = self.put(client, value)
                if status != 200:
                    failures.append((status, body))

        def read(client):
            start.wait(10)
            for _ in range(10):
                status = client.call("GET", "/play/v1/me")[0]
                if status != 200:
                    failures.append(status)
        threads = []
        for n, client in enumerate(clients):
            values = [(n + k) % 2 == 0 for k in range(8)]
            answers[client.player_id] = values
            threads += [threading.Thread(target=answer, args=(client, values)),
                        threading.Thread(target=read, args=(client,))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(failures, [])
        stored = self.stored()                                   # one JSON document: parses, every record there
        for client in clients:
            self.assertEqual(stored[client.player_id]["consent"]["collect"], answers[client.player_id][-1])
            self.assertEqual(stored[client.player_id]["consent"], self.service.players[client.player_id]["consent"])
        self.restart()
        self.assertEqual(sorted(self.service.consenting_players()["players"]),
                         sorted(pid for pid, values in answers.items() if values[-1]))

    def test_an_older_record_without_consent_is_unanswered_and_one_of_the_wrong_shape_stops_the_start(self):
        self.start()
        a = self.player("1001", "阿石")
        self.put(a, True)
        self.stopper()
        path = self.base / "data" / "play" / "players.json"
        data = json.loads(path.read_text("utf-8"))
        del data["players"][a.player_id]["consent"]
        path.write_text(json.dumps(data), "utf-8")
        self.start()
        self.assertEqual(self.consent_of(self.login("1001"))["state"], "unanswered")
        self.stopper()
        for bad in ({"collect": "yes", "version": 1, "at": 1.0}, {"collect": True, "version": 0, "at": 1.0},
                    {"collect": True, "version": 1}, {"collect": True, "version": 1, "at": 1.0, "x": 1}, True):
            with self.subTest(bad=bad):
                data["players"][a.player_id]["consent"] = bad
                path.write_text(json.dumps(data), "utf-8")
                with self.assertRaises(StoreError):
                    self.start()

    def test_a_record_that_cannot_be_written_changes_nothing(self):
        self.start()
        a = self.player("1001", "阿石")
        self.put(a, True)
        service = self.service
        real = service._save_players

        def broken():
            raise OSError("disk full")
        service._save_players = broken
        self.assert_error(self.put(a, False), 503, "server_busy")
        service._save_players = real
        self.assertEqual(service.players[a.player_id]["consent"]["collect"], True)
        self.assertEqual(self.consent_of(a)["state"], "granted")


# --------------------------------------------------------------------------- the erasure log and a rollback


class ConsentRollbackTests(ConsentCase):
    play_overrides = {"consent": on()}

    def erasure_settings(self, after_restore=None):
        log = str(self.base / "outside" / "erasures.jsonl")
        (self.base / "outside").mkdir(exist_ok=True)
        base_settings = PlayCase.settings
        self.settings = lambda **play: replace(base_settings(self, **dict({"erasure_log": log}, **play)),
                                               after_restore=after_restore).check()
        return log

    def noted(self, log):
        path = Path(log)
        lines = path.read_text("utf-8").splitlines() if path.exists() else []
        return [(e["player_id"], e["kind"]) for e in map(json.loads, lines)]

    def test_a_withdrawal_is_noted_and_a_rollback_declines_it_again(self):
        import shutil
        log = self.erasure_settings()
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.put(a, True)
        self.put(b, True)
        self.put(b, False)
        self.put(b, False)                                       # declined already: nothing more to note
        self.assertEqual(self.noted(log), [(b.player_id, "withdraw")])
        self.stopper()
        data = self.base / "data"
        shutil.copytree(data, self.base / "backup", ignore=shutil.ignore_patterns("*.lock"))              # the backup begins here: both said yes
        backup_began = self.clock[0]
        self.clock[0] += 60
        self.start()
        a = self.login("1001")
        self.put(a, False)
        self.stopper()
        shutil.rmtree(data)
        shutil.copytree(self.base / "backup", data)
        self.erasure_settings(after_restore=backup_began)
        self.start()
        self.assertEqual(self.service.players[a.player_id]["consent"]["collect"], False)
        self.assertEqual(self.service.players[a.player_id]["consent"]["version"], 1)
        self.assertEqual(self.service.consenting_players()["players"], [])
        self.assertEqual(self.stored()[a.player_id]["consent"]["collect"], False)
        self.assertIn("consent withdrawal(s) done again", self.log.getvalue())

    def test_a_withdrawal_the_log_cannot_note_changes_nothing(self):
        log = self.erasure_settings()
        self.start()
        a = self.player("1001", "阿石")
        self.put(a, True)
        Path(log).mkdir()                                        # a directory: the append fails
        self.assert_error(self.put(a, False), 500, "consent_incomplete")
        self.assertEqual(self.consent_of(a)["state"], "granted")
        Path(log).rmdir()
        self.assertEqual(self.put(a, False)[0], 200)
        self.assertEqual(self.noted(log), [(a.player_id, "withdraw")])


# --------------------------------------------------------------------------- the operators' list


class ConsentAdminTests(ConsentCase):
    play_overrides = {"consent": on()}

    def test_the_consenting_command_lists_the_ids_of_those_who_said_yes_to_the_current_notice(self):
        from theseed_server import play_admin
        self.start()
        a, b, c = self.player("1001", "阿石"), self.player("1002", "小滿"), self.player("1003", "阿木")
        self.put(a, True)
        self.put(b, False)
        self.assertEqual(play_admin.execute(self.service, {"command": "consenting"}),
                         {"enabled": True, "version": 1, "players": [a.player_id]})
        self.assertNotIn(c.player_id, play_admin.execute(self.service, {"command": "consenting"})["players"])
        args = play_admin.build_parser().parse_args(["--data", "x", "consenting"])
        self.assertEqual(args.command, "consenting")


if __name__ == "__main__":
    unittest.main()
