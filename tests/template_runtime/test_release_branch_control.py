from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest
from unittest import mock

from scripts import release_branch_control_smoke as subject


EXPECTED_CONTRACT = (
    "Default mode rejects known upstream-behind drift while reporting other upstream states; "
    "strict upstream sync requires a configured upstream with exact integer zero ahead/behind "
    "counts. Both modes require an identifiable head, reviewable history, and no unsafe tracked "
    "runtime/generated state."
)


class ReleaseBranchControlTests(unittest.TestCase):
    def run_main(
        self,
        *,
        upstream: str | None,
        counts: dict[str, object],
        args: list[str],
        branch: str = "feature/release-review",
        history: dict[str, int | None | bool] | None = None,
    ) -> tuple[int, dict]:
        history_payload = history or {
            "main_ref": "main",
            "ahead_main": 2,
            "behind_main": 0,
            "merge_base_exists": True,
        }
        output = io.StringIO()
        with (
            mock.patch.object(subject, "tracked_files", return_value=[]),
            mock.patch.object(subject, "branch_name", return_value=branch),
            mock.patch.object(subject, "git_text", return_value="a" * 40),
            mock.patch.object(subject, "upstream_ref", return_value=upstream),
            mock.patch.object(subject, "ahead_behind", return_value=counts),
            mock.patch.object(subject, "main_history", return_value=history_payload),
            mock.patch.object(subject, "status_entries", return_value=[]),
            mock.patch.object(sys, "argv", ["release_branch_control_smoke.py", *args]),
            contextlib.redirect_stdout(output),
        ):
            return_code = subject.main()
        return return_code, json.loads(output.getvalue())

    def test_exact_upstream_sync_predicate_fails_closed(self) -> None:
        cases = (
            ("missing_upstream", None, {"ahead": None, "behind": None}, False),
            ("missing_counts", "origin/feature", {}, False),
            ("unknown_ahead", "origin/feature", {"ahead": None, "behind": 0}, False),
            ("unknown_behind", "origin/feature", {"ahead": 0, "behind": None}, False),
            ("string_zero", "origin/feature", {"ahead": "0", "behind": 0}, False),
            ("boolean_zero", "origin/feature", {"ahead": False, "behind": 0}, False),
            ("ahead", "origin/feature", {"ahead": 1, "behind": 0}, False),
            ("behind", "origin/feature", {"ahead": 0, "behind": 1}, False),
            ("synchronized", "origin/feature", {"ahead": 0, "behind": 0}, True),
        )
        for name, upstream, counts, expected in cases:
            with self.subTest(name=name):
                self.assertIs(
                    subject.upstream_is_exactly_synchronized(upstream, counts),
                    expected,
                )

    def test_ahead_behind_preserves_git_left_right_order(self) -> None:
        with mock.patch.object(subject, "maybe_git_text", return_value="7\t3"):
            self.assertEqual(
                subject.ahead_behind("origin/feature"),
                {"ahead": 3, "behind": 7},
            )

    def test_ahead_behind_returns_unknown_for_malformed_git_output(self) -> None:
        for raw in ("", "1", "one two", "1 2 3"):
            with self.subTest(raw=raw), mock.patch.object(
                subject,
                "maybe_git_text",
                return_value=raw,
            ):
                self.assertEqual(
                    subject.ahead_behind("origin/feature"),
                    {"ahead": None, "behind": None},
                )

    def test_default_mode_reports_missing_upstream_without_failing(self) -> None:
        return_code, payload = self.run_main(
            upstream=None,
            counts={"ahead": None, "behind": None},
            args=[],
        )
        self.assertEqual(return_code, 0)
        self.assertTrue(payload["ok"])
        self.assertIsNone(payload["upstream"])
        self.assertEqual(payload["upstream_sync"], {"ahead": None, "behind": None})
        self.assertFalse(payload["require_upstream_synced"])
        self.assertEqual(payload["failures"], [])
        self.assertEqual(payload["contract"], EXPECTED_CONTRACT)

    def test_default_mode_preserves_configured_unknown_and_ahead_compatibility(self) -> None:
        cases = (
            ("malformed", {"ahead": None, "behind": None}),
            ("ahead", {"ahead": 1, "behind": 0}),
        )
        for name, counts in cases:
            with self.subTest(name=name):
                return_code, payload = self.run_main(
                    upstream="origin/feature",
                    counts=counts,
                    args=[],
                )
                self.assertEqual(return_code, 0)
                self.assertTrue(payload["ok"])
                self.assertFalse(payload["require_upstream_synced"])
                self.assertEqual(payload["failures"], [])

    def test_default_mode_reports_known_behind_once(self) -> None:
        return_code, payload = self.run_main(
            upstream="origin/feature",
            counts={"ahead": 0, "behind": 1},
            args=[],
        )
        self.assertEqual(return_code, 1)
        self.assertFalse(payload["ok"])
        self.assertEqual(
            payload["failures"],
            ["branch is behind upstream origin/feature: 1"],
        )

    def test_strict_mode_rejects_missing_malformed_and_ahead_with_exact_failures(self) -> None:
        cases = (
            (
                "missing",
                None,
                {"ahead": None, "behind": None},
                ["branch has no configured upstream"],
            ),
            (
                "malformed",
                "origin/feature",
                {"ahead": None, "behind": 0},
                ["branch is not synced with upstream origin/feature: {'ahead': None, 'behind': 0}"],
            ),
            (
                "ahead",
                "origin/feature",
                {"ahead": 1, "behind": 0},
                ["branch is not synced with upstream origin/feature: {'ahead': 1, 'behind': 0}"],
            ),
        )
        for name, upstream, counts, expected_failures in cases:
            with self.subTest(name=name):
                return_code, payload = self.run_main(
                    upstream=upstream,
                    counts=counts,
                    args=["--require-upstream-synced"],
                )
                self.assertEqual(return_code, 1)
                self.assertFalse(payload["ok"])
                self.assertTrue(payload["require_upstream_synced"])
                self.assertEqual(payload["failures"], expected_failures)

    def test_strict_behind_reports_only_the_exact_sync_root_cause(self) -> None:
        return_code, payload = self.run_main(
            upstream="origin/feature",
            counts={"ahead": 0, "behind": 1},
            args=["--require-upstream-synced"],
        )
        self.assertEqual(return_code, 1)
        self.assertFalse(payload["ok"])
        self.assertEqual(
            payload["failures"],
            ["branch is not synced with upstream origin/feature: {'ahead': 0, 'behind': 1}"],
        )

    def test_strict_mode_accepts_exact_zero_zero_sync(self) -> None:
        return_code, payload = self.run_main(
            upstream="origin/feature",
            counts={"ahead": 0, "behind": 0},
            args=["--require-upstream-synced"],
        )
        self.assertEqual(return_code, 0)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["require_upstream_synced"])
        self.assertEqual(payload["failures"], [])
        self.assertEqual(payload["contract"], EXPECTED_CONTRACT)

    def test_merged_main_exact_origin_main_sync_exempts_reviewable_history(self) -> None:
        history = {
            "main_ref": "origin/main",
            "ahead_main": 0,
            "behind_main": 0,
            "merge_base_exists": True,
        }
        return_code, payload = self.run_main(
            upstream="origin/main",
            counts={"ahead": 0, "behind": 0},
            args=["--require-upstream-synced"],
            branch="main",
            history=history,
        )
        self.assertEqual(return_code, 0)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["merged_main_context"])
        self.assertFalse(payload["reviewable_history_required"])
        self.assertEqual(payload["failures"], [])

    def test_main_without_upstream_keeps_expected_default_and_strict_failures(self) -> None:
        history = {
            "main_ref": "origin/main",
            "ahead_main": 0,
            "behind_main": 0,
            "merge_base_exists": True,
        }
        default_code, default_payload = self.run_main(
            upstream=None,
            counts={"ahead": None, "behind": None},
            args=[],
            branch="main",
            history=history,
        )
        strict_code, strict_payload = self.run_main(
            upstream=None,
            counts={"ahead": None, "behind": None},
            args=["--require-upstream-synced"],
            branch="main",
            history=history,
        )
        history_failure = "history ahead of main is too small for reviewable functional history: 0"
        self.assertEqual(default_code, 1)
        self.assertFalse(default_payload["merged_main_context"])
        self.assertTrue(default_payload["reviewable_history_required"])
        self.assertEqual(default_payload["failures"], [history_failure])
        self.assertEqual(strict_code, 1)
        self.assertFalse(strict_payload["merged_main_context"])
        self.assertTrue(strict_payload["reviewable_history_required"])
        self.assertEqual(
            strict_payload["failures"],
            ["branch has no configured upstream", history_failure],
        )


if __name__ == "__main__":
    unittest.main()
