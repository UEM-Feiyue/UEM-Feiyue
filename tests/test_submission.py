"""Submission import contract tests; no GitHub credentials or network required."""
import base64
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from scripts import import_completed_submission as module

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()


def fixture():
    record = {"version": 1, "category": "career", "author": "张同学", "year": "2026", "college": "某学院", "major": "某专业",
              "destination": "某企业", "program": "产品经理", "body": "## 我的经历\n\n具体经历。",
              "contact": ""}
    payload = base64.urlsafe_b64encode(json.dumps(record, ensure_ascii=False).encode()).decode().rstrip("=")
    signature = KEY.sign(module.SIGNING_CONTEXT + payload.encode(), padding.PKCS1v15(), hashes.SHA256())
    signed = base64.urlsafe_b64encode(signature).decode().rstrip("=")
    issue = {"number": 57, "title": "[飞跃手册投稿] [就业] 张同学 — 某企业 · 产品经理",
             "state_reason": "completed", "labels": [{"name": "submission:pending"}],
             "body": "### 经历\n\n<!-- uem-submission-v2:" + payload + ":" + signed + " -->"}
    return {"action": "closed", "sender": {"login": "reviewer"},
            "repository": {"full_name": "UEM-Feiyue/UEM-Feiyue"}, "issue": issue}


class SubmissionImportTests(unittest.TestCase):
    def test_import_idempotent_and_safe(self):
        event = fixture()
        with tempfile.TemporaryDirectory() as directory:
            path, created = module.import_event(event, Path(directory), PEM)
            self.assertTrue(created)
            self.assertEqual(path.name, "issue-57.md")
            text = path.read_text(encoding="utf-8")
            self.assertIn("source_issue: 57", text)
            self.assertIn("college: 某学院", text)
            self.assertIn("major: 某专业", text)
            self.assertIn("## 我的经历", text)
            self.assertFalse(module.import_event(event, Path(directory), PEM)[1])

    def test_only_completed_signed_closure_is_accepted(self):
        for edit in (lambda x: x.update(action="reopened"),
                     lambda x: x["issue"].update(state_reason="not_planned"),
                     lambda x: x["repository"].update(full_name="other/repo"),
                     lambda x: x["issue"].update(title="not a submission"),
                     lambda x: x["issue"].update(labels=[]),
                     lambda x: x["issue"].update(body="invalid")):
            event = fixture()
            edit(event)
            with self.subTest(event=event), self.assertRaises(ValueError):
                with tempfile.TemporaryDirectory() as directory:
                    module.import_event(event, Path(directory), PEM)

    def test_tampered_title_marker_or_signature_is_rejected(self):
        for mutate in (
            lambda e: e["issue"].__setitem__("title", e["issue"]["title"].replace("某企业", "其它企业")),
            lambda e: e["issue"].__setitem__("body", e["issue"]["body"] + "\n" + e["issue"]["body"]),
            lambda e: e["issue"].__setitem__("body", e["issue"]["body"].replace("v2:", "v2:A")),
            lambda e: e["issue"].__setitem__("body", e["issue"]["body"].replace(" -->", "A -->")),
        ):
            event = fixture()
            mutate(event)
            with self.assertRaises(ValueError):
                module.decode_issue(event["issue"], PEM)

    def test_route_cli_outputs_signed_team_and_refuses_invalid_signature(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            event_file = root / "event.json"
            output_file = root / "github_output.txt"
            event_file.write_text(json.dumps(fixture(), ensure_ascii=False), encoding="utf-8")
            env = {"GITHUB_EVENT_PATH": str(event_file), "GITHUB_OUTPUT": str(output_file), "UEM_APP_PRIVATE_KEY": PEM}
            with patch.dict(os.environ, env, clear=False), \
                    patch.object(module.sys, "argv", ["import_completed_submission.py", "--route"]), \
                    contextlib.redirect_stdout(io.StringIO()) as stdout:
                module.main()
            self.assertEqual(output_file.read_text(encoding="utf-8"), "team=career-reviewers\n")
            self.assertIn("career-reviewers", stdout.getvalue())

            tampered = fixture()
            tampered["issue"]["body"] = tampered["issue"]["body"].replace(" -->", "A -->")
            event_file.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
            output_file.write_text("", encoding="utf-8")
            with patch.dict(os.environ, env, clear=False), \
                    patch.object(module.sys, "argv", ["import_completed_submission.py", "--route"]):
                with self.assertRaises(ValueError):
                    module.main()
            self.assertEqual(output_file.read_text(encoding="utf-8"), "")


if __name__ == "__main__":
    unittest.main()
