import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock

from agentic_build.agents import SessionResult
from agentic_build.browser_test_author import author, fix_ruled_cases, parenthesize_text_reads, parse_cases
from agentic_build.outputs import OutputError


class BrowserTestAuthorTests(TestCase):
    def test_await_grouping_preserves_regex_and_requires_all_occurrences(self):
        expr = "await panel.textContent()"
        body = "assert.ok(" + expr + ".match(/a/)); assert.ok(" + expr + ".match(/b/))"
        edits = [{"old": expr + ".match(/a/)", "new": "(" + expr + ").match(/a/)"}]
        self.assertIsNone(parenthesize_text_reads(body, edits))
        edits.append({"old": expr + ".match(/copied context/)", "new": "(" + expr + ").match(/copied context/)"})
        self.assertEqual(parenthesize_text_reads(body, edits), body.replace(expr, "(" + expr + ")"))
        edits[1]["new"] += " || true"
        self.assertIsNone(parenthesize_text_reads(body, edits))
    def test_ruled_fix_only_changes_the_adjudicated_body(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "SPEC.md").write_text("Read the visible title", encoding="utf-8")
            run = mock.Mock(acceptance_dir="tests/acceptance", workspace=SimpleNamespace(path=root))
            run.config.limits.output_fix_attempts = 0
            state = {"criteria": ["AC-1", "AC-2"]}
            run.session.return_value = SessionResult(True, reply=json.dumps(
                {k: "assert.equal(await page.title(), 'old'); assert.equal(await page.title(), 'old')"
                 for k in state["criteria"]}))
            author(run, state)
            untouched = root / run.acceptance_dir / "test_ac_02.py"
            before = untouched.read_bytes()
            state["rulings_to_fix"] = [{"test": "test_ac_01.BrowserAcceptance.test_ac_1",
                                       "explanation": "Correct the title"}]
            state["disputes"] = {state["rulings_to_fix"][0]["test"]: 1}
            fixture = untouched.parent / "browser_probe.py"
            current_fixture = fixture.read_text()
            fixture.write_text(current_fixture.replace("timeout=180)", "timeout=60)"))
            run.session.return_value = SessionResult(True, reply=json.dumps(
                {"AC-1": [{"old": "'old'", "new": "'corrected'", "count": 2}]}))
            fix_ruled_cases(run, state)
            self.assertIn("corrected", (untouched.parent / "test_ac_01.py").read_text())
            self.assertEqual(untouched.read_bytes(), before)
            self.assertEqual(fixture.read_text(), current_fixture)
            self.assertEqual(state["disputes_before_revision"], state["disputes"])
            with self.assertRaisesRegex(OutputError, "match exactly 2"):
                fix_ruled_cases(run, state)

    def test_final_fenced_answer_after_prose(self):
        cases = {"AC-1": "assert.ok(await page.title())"}
        reply = "Here is the test.\n\n```json\n" + json.dumps(cases) + "\n```"
        self.assertEqual(parse_cases(reply, ["AC-1"]), cases)

    def test_mismatched_criteria_and_missing_assertions_are_rejected(self):
        for reply in ['{"AC-2": "assert.ok(true)"}', '{"AC-1": "await page.title()"}']:
            with self.subTest(reply=reply), self.assertRaises(OutputError):
                parse_cases(reply, ["AC-1"])

    def test_retry_uses_checkpointed_drafts(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "SPEC.md").write_text("public interface", encoding="utf-8")
            run = mock.Mock(acceptance_dir="tests/acceptance", workspace=SimpleNamespace(path=root))
            run.config.limits.output_fix_attempts = 0
            criteria = [f"AC-{i}" for i in range(1, 5)]
            state = {"criteria": criteria}

            def reply(ids):
                return SessionResult(True, reply=json.dumps({i: "assert.ok(await page.title())" for i in ids}))

            run.session.side_effect = [reply(criteria[:3]), SessionResult(False, "interrupted")]
            with self.assertRaisesRegex(OutputError, "interrupted"):
                author(run, state)
            self.assertEqual(list(state["browser_test_drafts"]), criteria[:3])
            run.session.reset_mock()
            run.session.side_effect = [reply(criteria[3:])]
            author(run, state)
            self.assertEqual(list(state["browser_test_drafts"]), criteria)
            self.assertEqual(run.session.call_args.args[4], "readonly")
            self.assertTrue(run.session.call_args.kwargs["reply_only"])
            self.assertEqual(run.session.call_count, 1)
            self.assertTrue((root / run.acceptance_dir / "browser_probe.py").is_file())
