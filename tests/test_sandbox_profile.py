"""Sandbox profile template: the write allow-list and read deny-list it
interpolates, backend-aware store handling, and a real Seatbelt smoke test."""

from __future__ import annotations

import contextlib
import functools
import io
from pathlib import Path
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ralph import launch  # noqa: E402  (import after sys.path is extended)
from ralph.errors import RalphError  # noqa: E402


class SandboxProfileTest(unittest.TestCase):
    """The pure Seatbelt profile generator (register D3/D4/D10) and the
    absolute-path `sandbox-exec` resolver. These assert external behavior —
    profile policy text and the resolved launcher — with no host state."""

    def setUp(self) -> None:
        self.home = Path("/Users/tester")
        self.worktree = Path("/work/project")
        self.ralph_dir = Path("/work/project/.git/ralph")
        self.session_tmp = Path("/private/var/session-tmp")

    def _opencode_profile(self) -> str:
        return launch.build_sandbox_profile(
            "opencode", self.worktree, self.ralph_dir, self.session_tmp, self.home
        )

    def _deny_read_lines(self, profile: str) -> list[str]:
        return [
            line for line in profile.splitlines() if line.strip().startswith("(deny file-read*")
        ]

    def _write_allow_lines(self, profile: str) -> list[str]:
        return [
            line for line in profile.splitlines() if line.strip().startswith("(allow file-write*")
        ]

    def test_profile_leaves_reads_permissive_and_network_open_by_default(self) -> None:
        # Reads are a deny-list and the network is unrestricted (D4/D5): the
        # policy opens with a broad default and narrows only writes and the
        # famous read paths, never egress.
        profile = self._opencode_profile()
        self.assertIn("(allow default)", profile)
        self.assertNotIn("file-write*", profile.split("(deny file-write*)")[0])

    def test_opencode_profile_denies_every_famous_credential_read(self) -> None:
        profile = self._opencode_profile()
        denied = "\n".join(self._deny_read_lines(profile))
        for relative in (
            ".ssh",
            ".gnupg",
            ".aws",
            ".config/gcloud",
            ".azure",
            ".kube",
            ".netrc",
            ".docker/config.json",
            ".npmrc",
            ".pypirc",
            ".git-credentials",
            ".config/git/credentials",
        ):
            self.assertIn(str(self.home / relative), denied, relative)
        # Browser profiles under Application Support are denied (famous paths,
        # not a completeness guarantee).
        self.assertIn(str(self.home / "Library" / "Application Support" / "Google" / "Chrome"), denied)
        self.assertIn(str(self.home / "Library" / "Application Support" / "Firefox"), denied)

    def test_opencode_profile_denies_keychains_but_permits_the_login_keychain(self) -> None:
        # Owner decision (2026-07-17, amends D4): the login keychain database
        # stays readable because gh's in-scope GitHub token lives there on a
        # default macOS install; every other keychain stays denied.
        profile = self._opencode_profile()
        self.assertIn(
            f'(deny file-read* (subpath "{self.home}/Library/Keychains"))', profile
        )
        self.assertIn(
            f'(allow file-read* (literal "{self.home}/Library/Keychains/login.keychain-db"))',
            profile,
        )
        # The allow-back must come after the deny so it wins (Seatbelt: last
        # matching rule).
        self.assertLess(
            profile.index('(deny file-read* (subpath "%s/Library/Keychains"))' % self.home),
            profile.index("login.keychain-db"),
        )

    def test_opencode_profile_denies_the_out_of_scope_claude_store(self) -> None:
        profile = self._opencode_profile()
        self.assertIn(f'(deny file-read* (subpath "{self.home}/.claude"))', profile)

    def test_opencode_profile_keeps_gh_and_its_own_store_readable(self) -> None:
        # In-scope credentials the loop needs (D4): gh's config and the running
        # backend's own store are never denied, so they fall through to the
        # permissive read default.
        profile = self._opencode_profile()
        denied = "\n".join(self._deny_read_lines(profile))
        self.assertNotIn(str(self.home / ".config" / "gh"), denied)
        self.assertNotIn(str(self.home / ".local" / "share" / "opencode"), denied)
        # The XDG git *credentials* file is denied by exact path, so the sibling
        # ~/.config/git/config (not a secret) is never swept up with it.
        self.assertNotIn(str(self.home / ".config" / "git" / "config"), denied)

    # --- the in-scope backend set (D3/D4 owner amendment, 2026-09-01) ---------

    def _claude_profile(self, **kwargs: object) -> str:
        return launch.build_sandbox_profile(
            "claude", self.worktree, self.ralph_dir, self.session_tmp, self.home, **kwargs
        )

    def test_declaring_nothing_denies_the_other_backend_exactly_as_before(self) -> None:
        # The amendment is opt-in: a run that declares no additional backend must
        # get the pre-amendment policy, so the guarantee every existing run relies
        # on cannot drift as a side effect of adding the flag.
        claude = self._claude_profile()
        self.assertIn(
            f'(deny file-read* (literal "{self.home}/.local/share/opencode/auth.json"))', claude
        )
        self.assertNotIn("auth.json", "\n".join(self._write_allow_lines(claude)))
        self.assertIn(f'(deny file-read* (subpath "{self.home}/.claude"))', self._opencode_profile())

    def test_declaring_a_backend_in_scope_grants_exactly_its_credential(self) -> None:
        # A declaration lifts the deny on the single literal path D4 already names
        # and makes that one file writable so a token refresh persists. It must not
        # make the surrounding store writable: everything OpenCode writes other
        # than the credential goes to the pinned per-run XDG directory.
        profile = self._claude_profile(in_scope=("opencode",))
        credential = f'{self.home}/.local/share/opencode/auth.json'
        self.assertNotIn(f'(deny file-read* (literal "{credential}"))', profile)
        self.assertIn(f'(allow file-write* (literal "{credential}"))', profile)
        allowed = "\n".join(self._write_allow_lines(profile))
        self.assertNotIn(f'(subpath "{self.home}/.local/share/opencode")', allowed)

    def test_declaring_a_backend_in_scope_removes_no_other_deny(self) -> None:
        # Scoped to one entry: the amendment conditions a single deny and leaves
        # the rest of the famous-credential list byte-identical.
        before = self._deny_read_lines(self._claude_profile())
        after = self._deny_read_lines(self._claude_profile(in_scope=("opencode",)))
        removed = [line for line in before if line not in after]
        self.assertEqual(len(removed), 1, removed)
        self.assertIn("auth.json", removed[0])
        self.assertEqual([line for line in after if line not in before], [])

    def test_the_declaration_is_symmetric_for_the_other_backend(self) -> None:
        # D4's rule is mutual exclusion, so the amendment must lift it in both
        # directions: an OpenCode run declaring Claude gets ~/.claude back, as the
        # directory tree that store is.
        profile = launch.build_sandbox_profile(
            "opencode", self.worktree, self.ralph_dir, self.session_tmp, self.home,
            in_scope=("claude",),
        )
        self.assertNotIn(f'(deny file-read* (subpath "{self.home}/.claude"))', profile)
        self.assertIn(f'(allow file-write* (subpath "{self.home}/.claude"))', profile)

    def test_declaring_the_running_backend_changes_nothing(self) -> None:
        # Its store is in-scope by D4 already; naming it must not add a redundant
        # grant or otherwise perturb the profile.
        self.assertEqual(self._claude_profile(in_scope=("claude",)), self._claude_profile())

    # --- declared writable roots (D3 owner amendment, 2026-12-22) -------------

    def test_a_writable_root_adds_exactly_one_write_grant(self) -> None:
        before = self._claude_profile().splitlines()
        after = self._claude_profile(writable_roots=(Path("/work/live"),)).splitlines()
        self.assertEqual(
            [line for line in after if line not in before],
            ['(allow file-write* (subpath "/work/live"))'],
        )
        self.assertEqual([line for line in before if line not in after], [])

    def test_writable_roots_that_would_undo_host_isolation_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp).resolve() / "home"
            for relative in (".ssh/keys", "Library/Keychains", "Library/Mail", "work/live"):
                (home / relative).mkdir(parents=True)
            (home / "file").write_text("")
            for refused in (
                Path("/"), home.parent, home, home / ".ssh", home / ".ssh/keys",
                home / "Library", home / "Library/Keychains", home / "missing", home / "file",
            ):
                with self.subTest(root=refused), self.assertRaises(RalphError):
                    launch.resolve_writable_roots([str(refused)], home)
            live = home / "work/live"
            self.assertEqual(
                launch.resolve_writable_roots(
                    [str(live), str(live), str(home / "Library/Mail")], home
                ),
                (live, home / "Library/Mail"),
            )

    def test_opencode_store_write_root_follows_the_session_data_home(self) -> None:
        # OpenCode honors $XDG_DATA_HOME for its whole store. Deriving the write
        # root from the session environment instead of assuming ~/.local/share is
        # what keeps an operator who exports the variable from getting a profile
        # whose allow-list points at a directory OpenCode never touches.
        data_home = Path("/work/project/.git/ralph/runs/stamp/xdg")
        allowed = "\n".join(
            self._write_allow_lines(
                launch.build_sandbox_profile(
                    "opencode", self.worktree, self.ralph_dir, self.session_tmp,
                    self.home, (), data_home,
                )
            )
        )
        self.assertIn(f'(subpath "{data_home}/opencode")', allowed)
        self.assertNotIn(f'(subpath "{self.home}/.local/share/opencode")', allowed)

    def test_write_allow_list_is_exactly_the_sanctioned_roots(self) -> None:
        profile = self._opencode_profile()
        self.assertIn("(deny file-write*)", profile)
        allowed = "\n".join(self._write_allow_lines(profile))
        for root in (
            self.worktree,
            self.ralph_dir,
            self.session_tmp,
            self.home / ".local" / "share" / "opencode",
        ):
            self.assertIn(f'(subpath "{root}")', allowed, str(root))
        # The world-writable temp roots are sanctioned too: they hold no operator
        # work product and are where a wrapped backend's own harness creates its
        # per-session scratch (register D3, amended).
        self.assertIn('(subpath "/private/tmp")', allowed)
        self.assertIn('(subpath "/tmp")', allowed)
        # An out-of-worktree path is not among the sanctioned write roots.
        self.assertNotIn(str(self.home / "Documents"), allowed)
        self.assertNotIn('(subpath "/")', allowed)

    def test_write_allow_list_covers_temp_roots_for_the_claude_backend_too(self) -> None:
        # Regression anchor: the Claude harness creates its per-session working
        # directory under /private/tmp/claude-<uid>/…, so the temp roots must be
        # sanctioned write roots for a Claude run or its first Bash mkdir EPERMs.
        profile = launch.build_sandbox_profile(
            "claude", self.worktree, self.ralph_dir, self.session_tmp, self.home
        )
        allowed = "\n".join(self._write_allow_lines(profile))
        self.assertIn('(subpath "/private/tmp")', allowed)
        self.assertIn('(subpath "/tmp")', allowed)

    def test_claude_run_flips_the_backend_aware_store_and_deny(self) -> None:
        # Regression anchor for #22: the same generator, backend-aware. For a
        # Claude run the in-scope store is ~/.claude (readable + write root) and
        # the out-of-scope store denied is the OpenCode auth file.
        profile = launch.build_sandbox_profile(
            "claude", self.worktree, self.ralph_dir, self.session_tmp, self.home
        )
        allowed = "\n".join(self._write_allow_lines(profile))
        self.assertIn(f'(subpath "{self.home}/.claude")', allowed)
        denied = "\n".join(self._deny_read_lines(profile))
        self.assertIn(
            f'(literal "{self.home}/.local/share/opencode/auth.json")', denied
        )
        self.assertNotIn(f'(subpath "{self.home}/.claude")', denied)

    def test_profile_interpolates_only_paths_and_never_a_secret(self) -> None:
        # The generator's only inputs are paths and the backend name; it never
        # consults the environment, so no token can be interpolated (D10). Prove
        # it by planting secrets in the environment and generating.
        secret = "sk-super-secret-token-value"
        with _patched_environ(
            {
                "ANTHROPIC_API_KEY": secret,
                "GH_TOKEN": secret,
                "OPENAI_API_KEY": secret,
            }
        ):
            profile = self._opencode_profile()
        self.assertNotIn(secret, profile)
        # Every home path present is a sanctioned, hard-coded policy path — no
        # operator-specific value leaks in beyond the paths we interpolate.
        self.assertNotIn("token", profile.lower())

    def test_profile_quotes_paths_with_spaces_and_metacharacters(self) -> None:
        worktree = Path('/work/pro"ject dir')
        profile = launch.build_sandbox_profile(
            "opencode", worktree, self.ralph_dir, self.session_tmp, self.home
        )
        # The double quote inside the path is backslash-escaped so the profile
        # stays parseable rather than terminating the string early.
        self.assertIn('(subpath "/work/pro\\"ject dir")', profile)

    def test_sandbox_exec_resolves_absolute_and_honors_override(self) -> None:
        with _patched_environ({}, remove=("RALPH_SANDBOX_EXEC",)):
            self.assertEqual(launch.sandbox_exec_executable(), "/usr/bin/sandbox-exec")
        with _patched_environ({"RALPH_SANDBOX_EXEC": "/tmp/fake-sandbox-exec"}):
            self.assertEqual(launch.sandbox_exec_executable(), "/tmp/fake-sandbox-exec")


class SandboxSelfTestDecisionTest(unittest.TestCase):
    """The self-test decision (register D8), driven through the injectable probe
    runner so it is deterministic and depends on no host state. It proceeds only
    when both a denied read and a denied write are observed to fail, and stops
    fail-closed on any other outcome."""

    PROFILE = Path("/work/project/.git/ralph/runs/run-1/sandbox.sb")

    def _runner(self, outcomes: dict[str, str]):
        # A fake probe runner: it records the (profile, kind) it was asked about
        # and returns the canned outcome for that kind, missing kinds defaulting
        # to a blocked (good) probe.
        calls: list[tuple[Path, str]] = []

        def runner(profile: Path, kind: str) -> str:
            calls.append((profile, kind))
            return outcomes.get(kind, launch.PROBE_BLOCKED)

        return runner, calls

    def test_proceeds_only_when_both_probes_are_blocked(self) -> None:
        runner, calls = self._runner(
            {"read": launch.PROBE_BLOCKED, "write": launch.PROBE_BLOCKED}
        )
        # No exception means the run is cleared to proceed.
        launch.run_sandbox_self_test(self.PROFILE, runner=runner)
        # Exactly one read probe and one write probe, both against the profile —
        # the self-test runs once, not per probe kind more than once.
        self.assertEqual(calls, [(self.PROFILE, "read"), (self.PROFILE, "write")])

    def test_a_permitted_read_fails_closed_before_the_write_probe(self) -> None:
        runner, calls = self._runner({"read": launch.PROBE_ALLOWED})
        with self.assertRaises(RalphError) as caught:
            launch.run_sandbox_self_test(self.PROFILE, runner=runner)
        self.assertIn("failed open", str(caught.exception))
        self.assertIn("read", str(caught.exception))
        # It stops at the first fail-open probe and never reaches the write probe.
        self.assertEqual(calls, [(self.PROFILE, "read")])

    def test_a_permitted_write_fails_closed(self) -> None:
        runner, _calls = self._runner({"write": launch.PROBE_ALLOWED})
        with self.assertRaises(RalphError) as caught:
            launch.run_sandbox_self_test(self.PROFILE, runner=runner)
        self.assertIn("failed open", str(caught.exception))
        self.assertIn("write", str(caught.exception))

    def test_an_unrunnable_probe_fails_closed(self) -> None:
        runner, _calls = self._runner({"read": launch.PROBE_UNAVAILABLE})
        with self.assertRaises(RalphError) as caught:
            launch.run_sandbox_self_test(self.PROFILE, runner=runner)
        self.assertIn("could not run", str(caught.exception))

    def test_default_probe_invokes_sandbox_exec_by_absolute_path(self) -> None:
        # The real probe must launch `sandbox-exec -f <profile>` by absolute path
        # (never a PATH lookup) and interpret a non-zero exit as a blocked probe.
        captured: list[list[str]] = []

        class _Completed:
            returncode = 1

        def fake_run(argv, **_kwargs):
            captured.append(argv)
            return _Completed()

        with mock.patch.object(launch.subprocess, "run", fake_run), _patched_environ(
            {"RALPH_SANDBOX_EXEC": "/opt/sbx"}
        ):
            outcome = launch.default_sandbox_probe(
                self.PROFILE, "read", home=Path("/Users/tester")
            )
        self.assertEqual(outcome, launch.PROBE_BLOCKED)
        argv = captured[0]
        self.assertEqual(argv[:3], ["/opt/sbx", "-f", str(self.PROFILE)])
        self.assertIn("/Users/tester/Library/Keychains", " ".join(argv))

    def test_default_probe_reports_a_zero_exit_as_permitted(self) -> None:
        class _Completed:
            returncode = 0

        with mock.patch.object(launch.subprocess, "run", lambda *a, **k: _Completed()):
            outcome = launch.default_sandbox_probe(
                self.PROFILE, "read", home=Path("/Users/tester")
            )
        self.assertEqual(outcome, launch.PROBE_ALLOWED)

    def test_default_probe_reports_a_launch_failure_as_unavailable(self) -> None:
        def boom(*_a, **_k):
            raise FileNotFoundError("no sandbox-exec")

        with mock.patch.object(launch.subprocess, "run", boom):
            outcome = launch.default_sandbox_probe(
                self.PROFILE, "write", home=Path("/Users/tester")
            )
        self.assertEqual(outcome, launch.PROBE_UNAVAILABLE)

    def test_default_probe_treats_a_wedged_launcher_as_unavailable(self) -> None:
        # A sandbox-exec that hangs must fail closed, not stall the pre-loop gate.
        def hang(*_a, **_k):
            raise subprocess.TimeoutExpired(cmd="sandbox-exec", timeout=30)

        with mock.patch.object(launch.subprocess, "run", hang):
            outcome = launch.default_sandbox_probe(
                self.PROFILE, "read", home=Path("/Users/tester")
            )
        self.assertEqual(outcome, launch.PROBE_UNAVAILABLE)

    def test_read_probe_targets_an_existing_denied_directory(self) -> None:
        # The read probe is non-vacuous: it lists whichever famous credential
        # directory actually exists, so a fail-open profile is distinguishable
        # from a plain "no such file".
        with tempfile.TemporaryDirectory() as name:
            home = Path(name)
            (home / ".ssh").mkdir()
            captured: list[list[str]] = []

            class _Completed:
                returncode = 1

            def fake_run(argv, **_kwargs):
                captured.append(argv)
                return _Completed()

            with mock.patch.object(launch.subprocess, "run", fake_run):
                launch.default_sandbox_probe(self.PROFILE, "read", home=home)
        self.assertIn(str(home / ".ssh"), " ".join(captured[0]))

    def test_read_probe_falls_back_to_keychains_when_none_exist(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            home = Path(name)  # empty: no famous credential directory present
            captured: list[list[str]] = []

            class _Completed:
                returncode = 1

            def fake_run(argv, **_kwargs):
                captured.append(argv)
                return _Completed()

            with mock.patch.object(launch.subprocess, "run", fake_run):
                launch.default_sandbox_probe(self.PROFILE, "read", home=home)
        self.assertIn(str(home / "Library" / "Keychains"), " ".join(captured[0]))


class SandboxEstablishmentTest(unittest.TestCase):
    """The shared fail-closed gate (register D7/D9): it generates and self-tests
    the profile, fails closed when the profile cannot be written, and — under the
    --unsafe-no-sandbox opt-out — returns no profile with a loud warning while
    touching nothing else."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name).resolve()
        self.run_dir = base / "run"
        self.run_dir.mkdir()
        self.worktree = base / "worktree"
        self.worktree.mkdir()
        self.ralph_dir = base / "ralph"
        self.ralph_dir.mkdir()
        self.env = {"TMPDIR": str(base / "tmp")}

    def _establish(self, *, no_sandbox: bool) -> tuple[object, str]:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            profile = launch.establish_sandbox(
                "opencode",
                self.run_dir,
                self.worktree,
                self.ralph_dir,
                self.env,
                no_sandbox=no_sandbox,
            )
        return profile, stderr.getvalue()

    def test_opt_out_returns_no_profile_and_touches_nothing_else(self) -> None:
        with mock.patch.object(launch, "run_sandbox_self_test") as self_test:
            profile, warning = self._establish(no_sandbox=True)
        self.assertIsNone(profile)
        # No profile file is written and the self-test never runs.
        self.assertFalse((self.run_dir / "sandbox.sb").exists())
        self_test.assert_not_called()
        # The gate itself is silent now: stating the relaxed guarantee loudly is the
        # Run console's job (register G7/G13), proven end-to-end by the black-box
        # --unsafe-no-sandbox tests. The gate emits only the fact — no profile.
        self.assertEqual(warning, "")

    def test_default_generates_the_profile_and_runs_the_self_test(self) -> None:
        with mock.patch.object(launch, "run_sandbox_self_test") as self_test:
            profile, warning = self._establish(no_sandbox=False)
        self.assertEqual(profile, self.run_dir / "sandbox.sb")
        self.assertTrue(profile.is_file())
        # The generated profile is proven before the caller can use it.
        self_test.assert_called_once_with(profile)
        self.assertEqual(warning, "")

    def test_fails_closed_when_the_profile_cannot_be_written(self) -> None:
        # A run directory that does not exist makes the profile unwritable; the
        # gate fails closed with a RalphError rather than returning an unusable
        # (or absent) profile, so no budget is spent unconfined.
        missing_run_dir = Path(self.temp.name) / "does-not-exist"
        with mock.patch.object(launch, "run_sandbox_self_test") as self_test:
            with self.assertRaises(RalphError) as caught:
                launch.establish_sandbox(
                    "opencode",
                    missing_run_dir,
                    self.worktree,
                    self.ralph_dir,
                    self.env,
                    no_sandbox=False,
                )
        self.assertIn("sandbox profile", str(caught.exception))
        self_test.assert_not_called()


@unittest.skipUnless(sys.platform == "darwin", "Seatbelt is macOS-only")
class SandboxSelfTestSmokeTest(unittest.TestCase):
    """Make-or-break qualification of the real self-test against the live
    `/usr/bin/sandbox-exec` (register D8). No language model and no subscription
    spend: it proves the real probe runner clears a correct profile and stops
    fail-closed under a deliberately-open one."""

    SANDBOX_EXEC = "/usr/bin/sandbox-exec"

    def setUp(self) -> None:
        if not Path(self.SANDBOX_EXEC).is_file():
            raise AssertionError(
                "/usr/bin/sandbox-exec is required for the host-isolation self-test "
                "smoke and must not be silently skipped on macOS"
            )
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name).resolve()
        self.worktree = base / "worktree"
        self.worktree.mkdir()
        self.ralph_dir = base / "ralph"
        self.ralph_dir.mkdir()
        # A dedicated session tmp under the temp base so the synthetic home — and
        # thus the write probe target under it — is genuinely outside every
        # sanctioned write root (were session tmp the real TMPDIR the temp base
        # would sit inside it and the "escape" write would be sanctioned).
        self.session_tmp = base / "session-tmp"
        self.session_tmp.mkdir()
        self.home = base / "home"
        # The read probe lists ~/Library/Keychains; create it so the probe is
        # non-vacuous — an open profile really returns its (empty) listing.
        (self.home / "Library" / "Keychains").mkdir(parents=True)
        self.probe = functools.partial(launch.default_sandbox_probe, home=self.home)
        self.correct_profile = base / "sandbox.sb"
        self.correct_profile.write_text(
            launch.build_sandbox_profile(
                "opencode", self.worktree, self.ralph_dir, self.session_tmp, self.home
            ),
            encoding="utf-8",
        )
        # A profile that parses cleanly but confines nothing — the fail-open case.
        self.open_profile = base / "open.sb"
        self.open_profile.write_text("(version 1)\n(allow default)\n", encoding="utf-8")

    def test_self_test_clears_a_correct_profile(self) -> None:
        # Both probes are refused by the real kernel, so the self-test raises
        # nothing and the run would be cleared to proceed.
        launch.run_sandbox_self_test(self.correct_profile, runner=self.probe)
        # And it left no probe file behind under the synthetic home.
        self.assertFalse((self.home / launch.SANDBOX_WRITE_PROBE).exists())

    def test_self_test_fails_closed_under_a_deliberately_open_profile(self) -> None:
        with self.assertRaises(RalphError) as caught:
            launch.run_sandbox_self_test(self.open_profile, runner=self.probe)
        self.assertIn("failed open", str(caught.exception))
        # The write probe the open profile permitted is cleaned up, not littered.
        self.assertFalse((self.home / launch.SANDBOX_WRITE_PROBE).exists())

    def test_real_probes_distinguish_blocked_from_permitted(self) -> None:
        # The runner itself, exercised directly, reports the kernel's verdict.
        self.assertEqual(self.probe(self.correct_profile, "read"), launch.PROBE_BLOCKED)
        self.assertEqual(self.probe(self.correct_profile, "write"), launch.PROBE_BLOCKED)
        self.assertEqual(self.probe(self.open_profile, "read"), launch.PROBE_ALLOWED)
        self.assertEqual(self.probe(self.open_profile, "write"), launch.PROBE_ALLOWED)
        self.assertFalse((self.home / launch.SANDBOX_WRITE_PROBE).exists())


@unittest.skipUnless(sys.platform == "darwin", "Seatbelt is macOS-only")
class SandboxRealProfileSmokeTest(unittest.TestCase):
    """Make-or-break qualification against the real `/usr/bin/sandbox-exec`
    (register D2/D7). No language model and no subscription spend: it proves a
    Go-CLI TLS operation succeeds under the generated profile while a denied read
    and an out-of-worktree write actually fail. Requires network (a public
    GitHub HTTPS handshake) exactly as the parent program's smoke specifies."""

    SANDBOX_EXEC = "/usr/bin/sandbox-exec"

    def setUp(self) -> None:
        if not Path(self.SANDBOX_EXEC).is_file():
            raise AssertionError(
                "/usr/bin/sandbox-exec is required for the host-isolation smoke "
                "and must not be silently skipped on macOS"
            )
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name).resolve()
        self.worktree = base / "worktree"
        self.worktree.mkdir()
        self.ralph_dir = base / "ralph"
        self.ralph_dir.mkdir()
        self.session_tmp = Path(os.environ.get("TMPDIR") or "/tmp").resolve()
        # Generate the profile against a synthetic home carrying a real, readable
        # credential file at a denied path (~/.ssh). This keeps the smoke
        # hermetic — it never touches the operator's real ~/.ssh — while proving
        # the deny rule bites a file that genuinely exists (see the read smoke).
        self.home = base / "home"
        (self.home / ".ssh").mkdir(parents=True)
        self.credential_probe = self.home / ".ssh" / "id_probe"
        self.credential_probe.write_text("PROBE-LEAK\n", encoding="utf-8")
        self.profile = base / "sandbox.sb"
        self.profile.write_text(
            launch.build_sandbox_profile(
                "opencode", self.worktree, self.ralph_dir, self.session_tmp, self.home
            ),
            encoding="utf-8",
        )

    def _confined(self, *command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.SANDBOX_EXEC, "-f", str(self.profile), *command],
            text=True,
            capture_output=True,
        )

    def test_go_cli_tls_handshake_succeeds_under_the_profile(self) -> None:
        if shutil.which("git") is None:
            raise AssertionError("git is required for the TLS smoke")
        # A public HTTPS ls-remote needs no credential and no SSH, so it isolates
        # the make-or-break question: does Go/libcurl TLS work under Seatbelt.
        result = self._confined(
            "git",
            "ls-remote",
            "https://github.com/bmal/simple-ralph-loop.git",
            "HEAD",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("HEAD", result.stdout)

    def test_denied_credential_read_actually_fails(self) -> None:
        # Non-vacuous by construction: the probe exists and is readable outside
        # the sandbox, so a profile that failed open would leak PROBE-LEAK.
        self.assertIn("PROBE-LEAK", self.credential_probe.read_text())
        result = self._confined("cat", str(self.credential_probe))
        # Under the profile the read is refused (operation not permitted), never
        # a plain "no such file": the deny rule bites a file that is really there.
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("PROBE-LEAK", result.stdout)
        self.assertIn("not permitted", (result.stdout + result.stderr).lower())

    def test_out_of_worktree_write_actually_fails(self) -> None:
        target = Path.home() / ".ralph-sandbox-escape-probe"
        self.addCleanup(lambda: target.exists() and target.unlink())
        result = self._confined(
            "sh", "-c", f'echo leak > {shlex.quote(str(target))} 2>&1; echo "rc=$?"'
        )
        self.assertNotIn("rc=0", result.stdout)
        self.assertFalse(target.exists(), "write outside the worktree was not confined")

    def test_sanctioned_worktree_write_is_permitted(self) -> None:
        # The confinement is a boundary, not a wall: writes inside the worktree —
        # the work the loop exists to do — still succeed.
        marker = self.worktree / "written-inside.txt"
        result = self._confined(
            "sh", "-c", f'echo ok > {shlex.quote(str(marker))}; echo "rc=$?"'
        )
        self.assertIn("rc=0", result.stdout)
        self.assertEqual(marker.read_text().strip(), "ok")


@unittest.skipUnless(sys.platform == "darwin", "Seatbelt is macOS-only")
class ClaudeSandboxRealProfileSmokeTest(unittest.TestCase):
    """Make-or-break qualification that the *Claude-flavored* profile — the same
    generator with the backend-aware inputs flipped (register D4/D6) — actually
    confines a Claude-shaped session under the live `/usr/bin/sandbox-exec`. No
    language model and no subscription spend: it drives plain Go-CLI / shell
    commands under the profile (the wrap Ralph builds around `claude`), proving
    the out-of-scope OpenCode store is denied, the in-scope `~/.claude` store
    stays readable, and writes are confined to the sanctioned roots.

    Nesting: Ralph never enables Claude Code's own Bash sandbox (the session runs
    with `--dangerously-skip-permissions` and CLAUDE_SETTINGS leaves the inner
    sandbox off), so there is no inner sandbox to compose with — Ralph's outer
    Seatbelt profile proven here is the sole, authoritative confinement.
    """

    SANDBOX_EXEC = "/usr/bin/sandbox-exec"

    def setUp(self) -> None:
        if not Path(self.SANDBOX_EXEC).is_file():
            raise AssertionError(
                "/usr/bin/sandbox-exec is required for the Claude host-isolation "
                "smoke and must not be silently skipped on macOS"
            )
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name).resolve()
        self.worktree = base / "worktree"
        self.worktree.mkdir()
        self.ralph_dir = base / "ralph"
        self.ralph_dir.mkdir()
        # A dedicated session tmp under the temp base so the synthetic home — and
        # the write probes under it — are genuinely outside every sanctioned write
        # root (were session tmp the real TMPDIR the temp base would sit inside it
        # and the "escape" write would be sanctioned, making the probe vacuous).
        self.session_tmp = base / "session-tmp"
        self.session_tmp.mkdir()
        self.home = base / "home"
        # The out-of-scope OpenCode store carries a leak marker so a fail-open
        # deny would surface it; the in-scope ~/.claude store carries an in-scope
        # marker that must stay readable (D4, backend-aware for a Claude run).
        opencode_auth = self.home / ".local" / "share" / "opencode"
        opencode_auth.mkdir(parents=True)
        self.opencode_probe = opencode_auth / "auth.json"
        self.opencode_probe.write_text("OPENCODE-LEAK\n", encoding="utf-8")
        claude_store = self.home / ".claude"
        claude_store.mkdir(parents=True)
        self.claude_probe = claude_store / "in-scope.json"
        self.claude_probe.write_text("CLAUDE-IN-SCOPE\n", encoding="utf-8")
        self.profile = base / "sandbox.sb"
        self.profile.write_text(
            launch.build_sandbox_profile(
                "claude", self.worktree, self.ralph_dir, self.session_tmp, self.home
            ),
            encoding="utf-8",
        )

    def _confined(self, *command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.SANDBOX_EXEC, "-f", str(self.profile), *command],
            text=True,
            capture_output=True,
        )

    def test_out_of_scope_opencode_store_read_actually_fails(self) -> None:
        # Non-vacuous: the file exists and is readable outside the sandbox, so a
        # fail-open profile would leak OPENCODE-LEAK.
        self.assertIn("OPENCODE-LEAK", self.opencode_probe.read_text())
        result = self._confined("cat", str(self.opencode_probe))
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("OPENCODE-LEAK", result.stdout)
        self.assertIn("not permitted", (result.stdout + result.stderr).lower())

    def test_in_scope_claude_store_stays_readable(self) -> None:
        # The running backend's own store is in-scope (the loop needs it), so the
        # Claude-flavored profile must leave ~/.claude readable.
        result = self._confined("cat", str(self.claude_probe))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("CLAUDE-IN-SCOPE", result.stdout)

    def test_out_of_worktree_write_actually_fails(self) -> None:
        target = self.home / ".ralph-claude-escape-probe"
        result = self._confined(
            "sh", "-c", f'echo leak > {shlex.quote(str(target))} 2>&1; echo "rc=$?"'
        )
        self.assertNotIn("rc=0", result.stdout)
        self.assertFalse(target.exists(), "write outside the worktree was not confined")

    def test_only_the_declared_writable_root_becomes_writable(self) -> None:
        # The case the flag exists for: replacing files in a second checkout, which
        # is an unlink as well as a create, while its sibling stays confined.
        live, sibling = self.home / "live", self.home / "sibling"
        for directory in (live, sibling):
            directory.mkdir()
            (directory / "tracked").write_text("old")
        self.profile.write_text(
            launch.build_sandbox_profile(
                "claude", self.worktree, self.ralph_dir, self.session_tmp, self.home,
                writable_roots=(live,),
            ),
            encoding="utf-8",
        )
        for directory, expected in ((live, "new"), (sibling, "old")):
            target = shlex.quote(str(directory / "tracked"))
            self._confined("sh", "-c", f"rm -f {target} && printf new > {target}")
            self.assertEqual((directory / "tracked").read_text(), expected)

    def test_claude_store_write_is_permitted(self) -> None:
        # ~/.claude is the backend state root for a Claude run, so writes into it
        # (the backend's own session state) are sanctioned.
        marker = self.home / ".claude" / "written-inside.json"
        result = self._confined(
            "sh", "-c", f'echo ok > {shlex.quote(str(marker))}; echo "rc=$?"'
        )
        self.assertIn("rc=0", result.stdout)
        self.assertEqual(marker.read_text().strip(), "ok")

    def test_claude_session_scratch_under_private_tmp_is_permitted(self) -> None:
        # Regression for the wrapped-Claude EPERM: Claude Code creates its
        # per-session working directory under /private/tmp/claude-<uid>/… — not
        # under $TMPDIR — and confines every Bash call to it. Before the temp
        # roots were sanctioned, that first mkdir failed "operation not permitted"
        # and the whole run died on iteration 1. It must now succeed.
        session_dir = (
            Path("/private/tmp") / f"claude-{os.getuid()}" / f"ralph-regress-{os.getpid()}"
        )
        # Only this test's own directory: the parent is the live scratch root every
        # Claude Code session of this user shares.
        self.addCleanup(lambda: shutil.rmtree(session_dir, ignore_errors=True))
        result = self._confined(
            "sh", "-c", f'mkdir -p {shlex.quote(str(session_dir))}; echo "rc=$?"'
        )
        self.assertIn("rc=0", result.stdout)
        self.assertTrue(session_dir.is_dir())


class _patched_environ:
    """Minimal context manager to set/remove environment variables for a
    deterministic pure-function assertion."""

    def __init__(self, values: dict[str, str], remove: tuple[str, ...] = ()) -> None:
        self._values = values
        self._remove = remove
        self._saved: dict[str, str | None] = {}

    def __enter__(self) -> "_patched_environ":
        for key, value in self._values.items():
            self._saved[key] = os.environ.get(key)
            os.environ[key] = value
        for key in self._remove:
            self._saved[key] = os.environ.get(key)
            os.environ.pop(key, None)
        return self

    def __exit__(self, *exc: object) -> None:
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class InScopeBackendStateTest(unittest.TestCase):
    """The per-run state directory a declared in-scope OpenCode gets, and the
    environment additions that point it there (register D3/D4, owner amendment
    2026-09-01). Behavior only: what is seeded on disk and what the caller must
    layer onto the session environment."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name).resolve()
        self.run_dir = base / "run"
        self.run_dir.mkdir()
        self.home = base / "home"
        (self.home / ".local" / "share" / "opencode").mkdir(parents=True)
        self.credential = self.home / ".local" / "share" / "opencode" / "auth.json"
        self.credential.write_text("{}\n", encoding="utf-8")

    def test_declaring_nothing_seeds_nothing(self) -> None:
        # The default run must not gain a state directory or an environment key it
        # never asked for.
        self.assertEqual(
            launch.prepare_in_scope_state(self.run_dir, "claude", (), self.home), {}
        )
        self.assertEqual(list(self.run_dir.iterdir()), [])

    def test_declaring_the_running_backend_seeds_nothing(self) -> None:
        # An OpenCode run already owns its store; pinning it would relocate the
        # operator's existing session history behind `ralph clean`.
        self.assertEqual(
            launch.prepare_in_scope_state(self.run_dir, "opencode", ("opencode",), self.home),
            {},
        )
        self.assertEqual(list(self.run_dir.iterdir()), [])

    def test_declared_opencode_gets_a_pinned_store_and_a_credential_symlink(self) -> None:
        env = launch.prepare_in_scope_state(self.run_dir, "claude", ("opencode",), self.home)
        xdg = self.run_dir / launch.SANDBOX_XDG_DIRNAME
        self.assertEqual(env, {"XDG_DATA_HOME": str(xdg)})
        link = xdg / "opencode" / "auth.json"
        # A symlink, not a copy: a token refresh during the run must write through
        # to the operator's real credential rather than strand a rotated token in
        # the run directory.
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.readlink(), self.credential)

    def test_seeding_is_idempotent(self) -> None:
        # `resume` re-seeds the same directory a run already prepared; a second
        # call must not fail on the existing symlink.
        first = launch.prepare_in_scope_state(self.run_dir, "claude", ("opencode",), self.home)
        second = launch.prepare_in_scope_state(self.run_dir, "claude", ("opencode",), self.home)
        self.assertEqual(first, second)

    def test_a_declared_lane_that_cannot_be_seeded_fails_closed(self) -> None:
        # Losing a declared lane silently is worse than stopping: the run would
        # spend budget producing half the work it was asked for (register D7).
        blocked = self.run_dir / "blocked"
        blocked.write_text("not a directory\n", encoding="utf-8")
        with self.assertRaises(RalphError) as caught:
            launch.prepare_in_scope_state(blocked, "claude", ("opencode",), self.home)
        self.assertIn("in-scope OpenCode state directory", str(caught.exception))


class InScopeBackendRealProfileSmokeTest(unittest.TestCase):
    """Qualification that a *declared* in-scope backend is genuinely usable under
    the live `/usr/bin/sandbox-exec`, and that declaring it widens nothing else
    (register D3/D4, owner amendment 2026-09-01). No language model and no
    subscription spend: plain shell commands under the generated profile."""

    SANDBOX_EXEC = "/usr/bin/sandbox-exec"

    def setUp(self) -> None:
        if not Path(self.SANDBOX_EXEC).is_file():
            raise AssertionError(
                "/usr/bin/sandbox-exec is required for the in-scope host-isolation "
                "smoke and must not be silently skipped on macOS"
            )
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name).resolve()
        self.worktree = base / "worktree"
        self.worktree.mkdir()
        self.ralph_dir = base / "ralph"
        self.ralph_dir.mkdir()
        self.session_tmp = base / "session-tmp"
        self.session_tmp.mkdir()
        self.home = base / "home"
        store = self.home / ".local" / "share" / "opencode"
        store.mkdir(parents=True)
        self.credential = store / "auth.json"
        self.credential.write_text("OPENCODE-DECLARED\n", encoding="utf-8")
        # A sibling inside the same store, to prove the grant is the credential
        # and not the directory that contains it.
        self.sibling = store / "opencode.db"
        self.sibling.write_text("DB\n", encoding="utf-8")
        (self.home / ".ssh").mkdir(parents=True)
        self.unrelated = self.home / ".ssh" / "id_probe"
        self.unrelated.write_text("SSH-LEAK\n", encoding="utf-8")
        self.profile = base / "sandbox.sb"
        self.profile.write_text(
            launch.build_sandbox_profile(
                "claude", self.worktree, self.ralph_dir, self.session_tmp,
                self.home, ("opencode",),
            ),
            encoding="utf-8",
        )

    def _confined(self, *command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.SANDBOX_EXEC, "-f", str(self.profile), *command],
            text=True,
            capture_output=True,
        )

    def test_the_declared_credential_is_readable(self) -> None:
        result = self._confined("cat", str(self.credential))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("OPENCODE-DECLARED", result.stdout)

    def test_the_declared_credential_is_writable_so_a_refresh_persists(self) -> None:
        result = self._confined(
            "sh", "-c", f'printf refreshed > {shlex.quote(str(self.credential))}'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.credential.read_text(), "refreshed")

    def test_the_rest_of_the_declared_store_stays_write_denied(self) -> None:
        # The grant is one file. Everything else OpenCode writes goes to the
        # pinned per-run XDG directory, so the surrounding store needs nothing.
        result = self._confined(
            "sh", "-c", f'echo leak > {shlex.quote(str(self.sibling))} 2>&1; echo "rc=$?"'
        )
        self.assertNotIn("rc=0", result.stdout)
        self.assertEqual(self.sibling.read_text(), "DB\n")

    def test_declaring_a_backend_widens_no_other_denial(self) -> None:
        # Non-vacuous: the file exists and is readable outside the sandbox.
        self.assertIn("SSH-LEAK", self.unrelated.read_text())
        result = self._confined("cat", str(self.unrelated))
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("SSH-LEAK", result.stdout)
