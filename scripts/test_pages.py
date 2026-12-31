"""Offline regression checks for Pages and architect passports."""

import html
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

if __package__:
    from . import generate_nexus_card as cards, validate_world as validator
else:
    import generate_nexus_card as cards
    import validate_world as validator



class PassportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.docs = root / "docs"
        self.cards = self.docs / "cards"
        self.cards.mkdir(parents=True)
        self.registry = self.docs / "builders.json"
        self.enterContext(patch.multiple(cards, BUILDERS_FILE=self.registry, CARDS_DIR=self.cards))
        self.enterContext(patch.multiple(validator, ROOT=root, REQUIRED_FILES=[]))
        self.enterContext(redirect_stdout(io.StringIO()))

    def register(self, handle="Seed-42", **fields):
        data = {"architects": [{"handle": handle, **fields}]}
        self.registry.write_text(json.dumps(data), encoding="utf-8")

    def test_valid_card(self):
        self.register(display_name="森 & <Tree>")
        self.assertEqual(cards.main(), 0)
        svg = ET.parse(self.cards / "Seed-42.svg")
        self.assertIn("@森 & <Tree>", svg.getroot().itertext())
        self.assertEqual(validator.main(), 0)

    def test_invalid_handles(self):
        outside = self.docs / "other.svg"
        for handle in ("../other", str(outside.with_suffix("")), r"a\b", "a/b", "", None, "a\n", "a" * 40):
            with self.subTest(handle=handle):
                self.register(handle)
                outside.write_text("<svg/>", encoding="utf-8")
                self.assert_rejected(outside)

    def test_linked_paths(self):
        self.register()
        other = self.docs / "Seed-42.svg"
        other.write_text("<svg/>", encoding="utf-8")
        target = self.cards / other.name
        for link in (target.hardlink_to, target.symlink_to):
            with self.subTest(link=link.__name__):
                link(other)
                self.assert_rejected(other)
                target.unlink()
        self.cards.rmdir()
        self.cards.symlink_to(self.docs, target_is_directory=True)
        self.assert_rejected(other)

    def assert_rejected(self, other):
        self.assertEqual(validator.main(), 1)
        with self.assertRaises(ValueError):
            cards.main()
        self.assertEqual(other.read_text(encoding="utf-8"), "<svg/>")

    def test_missing_or_malformed_card(self):
        self.register()
        self.assertEqual(validator.main(), 1)
        (self.cards / "Seed-42.svg").write_text("<svg>", encoding="utf-8")
        self.assertEqual(validator.main(), 1)

    def test_bad_xml_does_not_overwrite(self):
        target = self.cards / "Seed-42.svg"
        target.write_text("<svg/>", encoding="utf-8")
        self.register(display_name="A\u0001B")
        with self.assertRaises(ValueError):
            cards.main()
        self.assertEqual(target.read_text(encoding="utf-8"), "<svg/>")


class TelemetryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.script = "scripts/update_pages_data.mjs"
        (self.root / "scripts").mkdir()
        shutil.copyfile(Path(__file__).resolve().parents[1] / self.script, self.root / self.script)
        (self.root / "docs").mkdir()
        (self.root / "docs/builders.json").write_text('{"architects":[]}', encoding="utf-8")
        self.telemetry = self.root / "docs/data/telemetry.json"
        self.git("init", "-q")
        self.git("config", "user.name", "Contributor")
        self.git("config", "user.email", "test@example.org")
        self.git("config", "commit.gpgSign", "false")
        self.git("add", ".")
        self.git("commit", "-qm", "Initial content")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, encoding="utf-8").strip()

    def update(self):
        subprocess.run(["node", self.script], cwd=self.root, check=True, env={**os.environ, "OFFLINE": "1"})
        return json.loads(self.telemetry.read_text(encoding="utf-8"))

    def test_skill_reference_counts_including_faq_and_json_ld(self):
        source = Path(__file__).resolve().parents[1]
        pages = {"index.html": 3, "en/index.html": 3, "ja/index.html": 2}
        for page in pages:
            target = self.root / "docs" / page
            target.parent.mkdir(exist_ok=True)
            shutil.copyfile(source / "docs" / page, target)
        refs = self.root / "kernel/skills/the-seed-kernel/references"
        refs.mkdir(parents=True)
        for count in (1, 2):
            (refs / f"{count}.md").touch()
            self.update()
            for page, mentions in pages.items():
                content = (self.root / "docs" / page).read_text(encoding="utf-8")
                self.assertEqual(re.findall(r"SKILL\.md[^\d\n]*(\d+)", content), [str(count)] * mentions, page)
            self.assertIn(f"plus {count} reference specs", (self.root / "docs/llms.txt").read_text(encoding="utf-8"))
            self.assertIn(f"skill references: {count}", (self.root / "docs/llms-full.txt").read_text(encoding="utf-8"))

    def test_counts_leave_pr_and_commit_titles_alone(self):
        title = "Update SKILL.md and 2 examples"
        self.git("commit", "--allow-empty", "-qm", title)
        source = Path(__file__).resolve().parents[1]
        pages = [self.root / "docs" / name for name in ("index.html", "en/index.html", "ja/index.html")]
        for page in pages:
            page.parent.mkdir(exist_ok=True)
            shutil.copyfile(source / page.relative_to(self.root), page)
        self.telemetry.parent.mkdir()
        pr = {"number": 1, "title": title, "updated_at": "2026-01-01", "author": "test", "url": "#1"}
        self.telemetry.write_text(json.dumps({"open_prs": [pr]}), encoding="utf-8")
        self.update()
        for page in pages:
            with self.subTest(page=page.name, language=page.parent.name):
                self.assertEqual(page.read_text(encoding="utf-8").count(title), 2)

    def test_feed_updated_tracks_new_pr_and_stays_stable(self):
        updated = "2099-01-03T12:00:00Z"
        stub = """
            globalThis.fetch = async url => ({
                ok: true, json: async () => url.includes('/pulls?') ?
                    [{number: 1, title: 'RFC', updated_at: process.argv[1], html_url: '#1'}] : {}
            });
            await import('./scripts/update_pages_data.mjs');
        """
        self.update()
        for changed in ("true", "false"):
            log = subprocess.check_output(["node", "--input-type=module", "-e", stub, updated],
                                          cwd=self.root, env={**os.environ, "OFFLINE": "0"}, encoding="utf-8")
            self.assertIn(f"changed={changed}", log)
            feed = (self.root / "docs/feed.xml").read_text(encoding="utf-8")
            self.assertIn(f"<updated>{updated}</updated>", feed.split("<entry>")[0])

    def test_sync_commit_does_not_refresh_itself(self):
        def sync(day):
            stub = """
                globalThis.fetch = async url => ({
                    ok: true, json: async () => url.includes('/pulls?') ? [] :
                        url.endsWith('/the-seed') ? { pushed_at: process.argv[1] } : {}
                });
                await import('./scripts/update_pages_data.mjs');
            """
            subprocess.run(
                ["node", "--input-type=module", "-e", stub, f"2026-01-{day:02}T12:00:00Z"],
                cwd=self.root, check=True, env={**os.environ, "OFFLINE": "0"},
            )

        subject = "chore(pages): auto-sync live telemetry, RFCs, llms.txt & sitemap [skip ci]"
        for i in range(7):
            self.git("commit", "--allow-empty", "-qm", f"Change {i}")
        sync(1)
        self.git("add", "docs")
        self.git("commit", "-qm", subject, "--author=github-actions[bot] <bot@example.org>")
        sync(2)
        self.assertEqual(self.git("diff", "--stat", "--", "docs"), "")
        self.git("commit", "--allow-empty", "-qm", "Next feature")
        sync(3)
        data = json.loads(self.telemetry.read_text(encoding="utf-8"))
        self.assertEqual(data["repo"]["pushed_at"], "2026-01-03T12:00:00Z")
        self.assertEqual([c["subject"] for c in data["commits"]],
                         ["Next feature"] + [f"Change {i}" for i in reversed(range(7))])

    def test_offline_keeps_cached_stars_but_refreshes_head(self):
        data = self.update()
        data["repo"]["stars"] = 42
        self.telemetry.write_text(json.dumps(data), encoding="utf-8")
        self.git("commit", "--allow-empty", "-qm", "New content")
        data = self.update()
        self.assertEqual(data["repo"]["stars"], 42)
        self.assertEqual(data["repo"]["head_sha"], self.git("rev-parse", "--short", "HEAD"))
        self.assertEqual(data["repo"]["head_sha"], data["commits"][0]["sha"])


class HomepageTests(unittest.TestCase):
    def test_winged_fantasy_preview(self):
        app = Path(__file__).resolve().parents[1] / "docs/assets/app.js"
        harness = """
            let change;
            const select = { addEventListener: (_, callback) => { change = callback; } };
            const rows = {}, packet = {};
            const elements = {
                'nexus-target-select': select, 'nexus-skill-rows': rows, 'nexus-packet-json': packet
            };
            const document = {
                documentElement: { dataset: {} }, querySelectorAll: () => [], querySelector: () => null,
                getElementById: id => elements[id]
            };
            const window = { matchMedia: () => ({ matches: true }) };
            const fetch = async () => ({ ok: false });
            const crypto = {};
        """
        run = """
            select.value = 'winged_fantasy';
            await change();
            console.log(packet.textContent);
        """
        output = subprocess.check_output(
            ["node", "--input-type=module"], input=(harness + app.read_text(encoding="utf-8") + run).encode()
        )
        self.assertEqual(json.loads(output)["proficiencies"], {
            "melee_blade": 779, "aerial_parry": 576, "rune_forging": 450, "wind_navigation": 420,
        })

    def test_preview_skill_names_and_scores_match_profiles(self):
        import yaml

        root = Path(__file__).resolve().parents[1]
        app = (root / "docs/assets/app.js").read_text(encoding="utf-8")
        harness = """
            const rows = {}, packet = {}, select = { addEventListener() {} };
            const document = {
                documentElement: { dataset: {} }, querySelectorAll: () => [], querySelector: () => null,
                getElementById: id => ({
                    'nexus-target-select': select, 'nexus-skill-rows': rows, 'nexus-packet-json': packet
                })[id]
            };
            const window = { matchMedia: () => ({ matches: true }) };
            const fetch = async () => ({ ok: false });
            const crypto = {};
        """
        run = """
            for (const value of Object.keys(NEXUS_PROFILES)) {
                select.value = value;
                await renderNexusSim();
                console.log(JSON.stringify([value, JSON.parse(packet.textContent).proficiencies]));
            }
        """
        output = subprocess.check_output(["node", "--input-type=module"], input=(harness + app + run).encode())
        previews = dict(json.loads(row) for row in output.splitlines())
        scores = {"one_handed_sword": 820, "parry_deflection": 640, "blacksmithing": 500, "tracking_scouting": 420}
        for name in ("winged_fantasy_realm", "ballistic_frontier", "social_crafting_v1"):
            with self.subTest(name=name):
                path = root / "seed/profiles" / f"{name}.yaml"
                skills = yaml.safe_load(path.read_text(encoding="utf-8"))["skills"]
                expected = {}
                for source, score in scores.items():
                    rule = skills["map"].get(source, {})
                    expected[rule.get("local", source)] = round(score * rule.get("ratio", skills["default_ratio"]))
                self.assertEqual(previews[name.removesuffix("_realm")], expected)

    def test_literal_title_and_stable_slots(self):
        source = Path(__file__).resolve().parents[1]
        git_dir = subprocess.check_output(
            ["git", "rev-parse", "--absolute-git-dir"], cwd=source, text=True
        ).strip()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "scripts").mkdir()
        script = "scripts/update_pages_data.mjs"
        shutil.copyfile(source / script, root / script)
        docs = root / "docs"
        (docs / "data").mkdir(parents=True)
        (docs / "builders.json").write_text('{"architects":[]}', encoding="utf-8")
        title = "RFC $& $1 $2 $$ <draft>"
        pr = {"number": 1, "title": title, "updated_at": "2026-01-01", "author": "test", "url": "#1"}
        (docs / "data/telemetry.json").write_text(json.dumps({"open_prs": [pr]}), encoding="utf-8")
        pages = [docs / name for name in ("index.html", "en/index.html", "ja/index.html")]
        for page in pages:
            page.parent.mkdir(exist_ok=True)
            shutil.copyfile(source / page.relative_to(root), page)

        def update():
            subprocess.run(
                ["node", script], cwd=root, check=True,
                env={**os.environ, "OFFLINE": "1", "GIT_DIR": git_dir},
            )
            return [page.read_bytes() for page in pages]

        first = update()
        for content in first:
            page = content.decode("utf-8")
            self.assertEqual(page.count(html.escape(title)), 1)
            for name in ("PILL_DATE", "KPI_STRIP", "BOT_META", "RFC_LIST", "COMMIT_LIST", "ECO_001", "ECO_002"):
                for end in ("START", "END"):
                    self.assertEqual(page.count(f"<!-- BOT:{end}:{name} -->"), 1)
        self.assertEqual(first, update())


if __name__ == "__main__":
    unittest.main()
