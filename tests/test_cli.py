"""The claude-supervisor command line: version, status, usage and exit codes."""

from __future__ import annotations

import os
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

CLI = Path(__file__).resolve().parent.parent / "root/usr/bin/claude-supervisor"
FAKE = Path(__file__).resolve().parent / "fake_claude.py"
# Run from inside tmux, as on a seat, every tmux these tests start would
# otherwise default to the server holding the person's own session.
os.environ.pop("TMUX", None)
os.environ.pop("TMUX_PANE", None)


def run(*args: str, path: str | None = None, env: dict | None = None) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, **(env or {})}
    env["PATH"] = path if path is not None else os.environ["PATH"]
    return subprocess.run(
        [sys.executable, str(CLI), *args], capture_output=True, text=True, env=env, check=False
    )


FAKE_TMUX = """#!/bin/sh
echo "$@" >> "$FAKE_TMUX_DIR/argv"
if [ -e "$FAKE_TMUX_DIR/fail" ]; then echo "no server running on /tmp/tmux-1/default" >&2; exit 1; fi
case "$1" in
  display-message) cat "$FAKE_TMUX_DIR/mode" ;;
  capture-pane) cat "$FAKE_TMUX_DIR/screen" ;;
esac
"""
IDLE = "some output\n\n" + "─" * 20 + "\n❯\xa0\n" + "─" * 20 + "\n  ? for shortcuts\n"


class ClearTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        (self.dir / "bin").mkdir()
        (self.dir / "bin/tmux").write_text(FAKE_TMUX)
        (self.dir / "bin/tmux").chmod(0o755)
        self.env = {
            "CLAUDE_SUPERVISOR_RUNTIME_DIR": str(self.dir / "run"),
            "FAKE_TMUX_DIR": str(self.dir),
            "TMUX": "/tmp/tmux-1/default,1,0",
            "TMUX_PANE": "%7",
        }
        self.path = f"{self.dir / 'bin'}:{os.environ['PATH']}"

    def clear(self, screen: str = IDLE, mode: str = "0\n", **env: str) -> subprocess.CompletedProcess[str]:
        (self.dir / "screen").write_text(screen)
        (self.dir / "mode").write_text(mode)
        return run("clear", env={**self.env, **env}, path=self.path)

    def argv(self) -> list[str]:
        log = self.dir / "argv"
        return log.read_text().splitlines() if log.exists() else []

    def test_types_clear_into_an_idle_pane(self) -> None:
        result = self.clear()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.argv()[-1], "send-keys -t %7 /clear Enter")
        self.assertEqual(len(self.argv()), 3)

    def test_refuses_a_pane_in_copy_mode(self) -> None:
        result = self.clear(mode="1\n")
        self.assertEqual(result.returncode, 1)
        self.assertIn("in-mode", result.stderr)
        self.assertFalse(any(line.startswith("send-keys") for line in self.argv()))

    def test_refuses_a_running_turn(self) -> None:
        for spinner in ("✻ Thinking… (12s · esc to interrupt)", "✢ Working… (1m 3s)", "esc to interrupt"):
            result = self.clear(screen=spinner + "\n" + IDLE)
            self.assertEqual(result.returncode, 1, spinner)
            self.assertIn("busy", result.stderr)
        self.assertFalse(any(line.startswith("send-keys") for line in self.argv()))

    def test_refuses_text_in_the_input_box(self) -> None:
        typed = "out\n" + "─" * 20 + "\n❯ half a sentence\n" + "─" * 20 + "\n"
        for screen in (typed, "out\n❯\n", "─" * 20 + "\n❯\n"):
            result = self.clear(screen=screen)
            self.assertEqual(result.returncode, 1)
            self.assertIn("not-empty-prompt", result.stderr)
        self.assertFalse(any(line.startswith("send-keys") for line in self.argv()))

    def test_a_spinner_above_the_bottom_25_lines_is_history(self) -> None:
        result = self.clear(screen="✻ Thinking… (12s · esc to interrupt)\n" + "x\n" * 30 + IDLE)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_tmux_that_fails_is_reported_and_types_nothing(self) -> None:
        (self.dir / "fail").write_text("")
        result = self.clear()
        self.assertEqual(result.returncode, 1)
        self.assertIn("cannot run tmux (no server running on /tmp/tmux-1/default)", result.stderr)
        self.assertEqual(self.argv(), ["display-message -p -t %7 #{pane_in_mode}"])

    def test_no_session_and_no_tmux_exits_1(self) -> None:
        result = self.clear(TMUX="", TMUX_PANE="")
        self.assertEqual(result.returncode, 1)
        self.assertIn("no session to clear", result.stderr)
        self.assertEqual(self.argv(), [])

    def serve(self, *replies: dict) -> list[dict]:
        """A run session on the socket answering each request in turn; what it was asked."""
        sock = self.dir / "run/control.sock"
        sock.parent.mkdir(exist_ok=True)
        sock.unlink(missing_ok=True)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(sock))
        server.listen(len(replies))
        self.addCleanup(server.close)
        seen: list[dict] = []

        def answer() -> None:
            for reply in replies:
                conn, _ = server.accept()
                with conn:
                    seen.append(json.loads(conn.makefile().readline()))
                    conn.sendall(json.dumps(reply).encode() + b"\n")

        thread = threading.Thread(target=answer, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        return seen

    def test_outside_tmux_the_run_session_is_asked_to_clear_when_idle(self) -> None:
        for reply in ({"ok": True}, {"ok": False, "error": "not idle (busy, 0 held)"}):
            seen = self.serve(reply)
            result = run("clear", env={**self.env, "TMUX": "", "TMUX_PANE": ""}, path=self.path)
            self.assertEqual(result.returncode, 0 if reply["ok"] else 1, result.stderr)
            if not reply["ok"]:
                self.assertIn("not idle", result.stderr)
            self.assertEqual(seen, [{"op": "command", "line": "/clear", "idle_only": True}])
        self.assertEqual(self.argv(), [])

    def test_in_its_own_tmux_pane_the_run_session_is_asked(self) -> None:
        status = {"ok": True, "terminal": "tmux", "tmux_socket": "claude-agent"}
        seen = self.serve(status, {"ok": True})
        result = self.clear(TMUX="/tmp/tmux-1/claude-agent,1,0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(seen, [{"op": "status"}, {"op": "command", "line": "/clear", "idle_only": True}])
        self.assertEqual(self.argv(), [])

    def test_a_run_session_on_another_tmux_server_is_not_this_panes(self) -> None:
        seen = self.serve({"ok": True, "terminal": "tmux", "tmux_socket": "claude-agent"})
        result = self.clear()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(seen, [{"op": "status"}])
        self.assertEqual(self.argv()[-1], "send-keys -t %7 /clear Enter")


class CliTest(unittest.TestCase):
    def test_version(self) -> None:
        result = run("--version")
        self.assertEqual(result.returncode, 0)
        self.assertRegex(result.stdout, r"^claude-supervisor \d+\.\d+\.\d+\n$")

    def test_claude_agent_is_an_alias_until_3(self) -> None:
        alias = CLI.with_name("claude-agent")
        self.assertEqual(os.readlink(alias), "claude-supervisor")
        result = subprocess.run(
            [sys.executable, str(alias), "--version"], capture_output=True, text=True, check=False
        )
        self.assertRegex(result.stdout, r"^claude-supervisor \d+\.\d+\.\d+\n$")

    def test_old_settings_are_read_with_a_warning(self) -> None:
        with tempfile.TemporaryDirectory() as runtime:
            result = run("stop", env={"CLAUDE_AGENT_RUNTIME_DIR": runtime, "TMUX_TMPDIR": runtime})
            self.assertEqual(result.returncode, 1)
            self.assertIn("CLAUDE_AGENT_RUNTIME_DIR is deprecated", result.stderr)
            self.assertIn("no session is running", result.stderr)

    def test_usage_error_exits_2(self) -> None:
        result = run("frobnicate")
        self.assertEqual(result.returncode, 2)
        self.assertIn("claude-supervisor status", result.stderr)

    def test_requests_without_a_session_exit_1(self) -> None:
        with tempfile.TemporaryDirectory() as runtime:
            env = {"CLAUDE_SUPERVISOR_RUNTIME_DIR": runtime, "TMUX_TMPDIR": runtime}
            for args in (["send", "hi"], ["stop"], ["attach"]):
                result = run(*args, env=env)
                self.assertEqual(result.returncode, 1, args)
                self.assertIn("no session is running", result.stderr)

    def test_run_holds_a_session_that_send_reaches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "CLAUDE_SUPERVISOR_RUNTIME_DIR": tmp,
                "CLAUDE_SUPERVISOR_CLAUDE": str(FAKE),
                "FAKE_CLAUDE_DIR": tmp,
                "TMUX_TMPDIR": tmp,
            }
            agent = subprocess.Popen(
                [sys.executable, str(CLI), "run"],
                env={**os.environ, **env},
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                deadline = time.time() + 10
                while time.time() < deadline and "idle" not in run("status", env=env).stdout:
                    time.sleep(0.2)
                result = run("send", "--wait", "hello", env=env)
                self.assertEqual((result.returncode, result.stdout), (0, "echo: hello\n"))
                if shutil.which("tmux"):
                    self.check_tmux_attach(Path(tmp), env)
                self.assertEqual(run("send", "exit", env=env).returncode, 0)
                self.assertEqual(agent.wait(10), 3)
            finally:
                if agent.poll() is None:
                    agent.terminate()
                    agent.wait(10)
                if shutil.which("tmux"):
                    server = ["tmux", "-L", "claude-agent", "kill-server"]
                    subprocess.run(server, env=env | {"PATH": os.environ["PATH"]}, check=False)

    def check_tmux_attach(self, tmp: Path, env: dict) -> None:
        """attach runs tmux on the session's own server; a stand-in tmux shows how."""
        stub = tmp / "bin"
        stub.mkdir()
        (stub / "tmux").write_text('#!/bin/sh\necho "$@"\n')
        (stub / "tmux").chmod(0o755)
        path = f"{stub}:{os.environ['PATH']}"
        target = "-L claude-agent attach-session -t =claude-agent:"
        self.assertEqual(run("attach", env=env, path=path).stdout, f"{target} -r\n")
        self.assertEqual(run("attach", "--rw", env=env, path=path).stdout, f"{target}\n")

    def start(self, tmp: str, **extra: str) -> subprocess.Popen[str]:
        # TMUX_TMPDIR: a tmux server under tmp, not the shared one in
        # /tmp/tmux-UID that a real supervisor on this host uses.
        env = {
            "CLAUDE_SUPERVISOR_RUNTIME_DIR": tmp,
            "CLAUDE_SUPERVISOR_CLAUDE": str(FAKE),
            "FAKE_CLAUDE_DIR": tmp,
            "TMUX_TMPDIR": tmp,
            **extra,
        }
        agent = subprocess.Popen(
            [sys.executable, str(CLI), "run"],
            env={**os.environ, **env},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )

        def reap() -> None:
            # SIGTERM, which the CLI passes on: SIGKILL would leave its
            # supervisor running with nobody to stop it.
            if agent.poll() is None:
                agent.terminate()
                try:
                    agent.wait(10)
                except subprocess.TimeoutExpired:
                    agent.kill()
            if shutil.which("tmux"):
                server = ["tmux", "-L", "claude-agent", "kill-server"]
                subprocess.run(
                    server, env={**os.environ, "TMUX_TMPDIR": tmp}, capture_output=True, check=False
                )

        self.addCleanup(reap)
        deadline = time.time() + 10
        while time.time() < deadline and "idle" not in run("status", env=env).stdout:
            time.sleep(0.2)
        return agent

    def test_send_wait_waits_for_its_own_turn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {"CLAUDE_SUPERVISOR_RUNTIME_DIR": tmp}
            agent = self.start(tmp)
            self.assertEqual(run("send", "slow 2", env=env).returncode, 0)
            time.sleep(0.5)
            result = run("send", "--wait", "mine", env=env)
            self.assertEqual(result.stdout, "echo: mine\n")
            run("send", "exit", env=env)
            agent.wait(10)
            assert agent.stderr is not None  # stderr=PIPE
            agent.stderr.close()

    def test_run_restarts_a_bridge_that_dies_and_stops_it_at_the_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # No token file: the bridge exits at once, every time.
            agent = self.start(
                tmp,
                CLAUDE_SUPERVISOR_MATRIX_HOMESERVER="http://127.0.0.1:9",
                CLAUDE_SUPERVISOR_MATRIX_TOKEN_FILE=str(Path(tmp) / "missing"),
            )
            time.sleep(6.5)
            run("send", "exit", env={"CLAUDE_SUPERVISOR_RUNTIME_DIR": tmp})
            self.assertEqual(agent.wait(10), 3)
            assert agent.stderr is not None  # stderr=PIPE
            log = agent.stderr.read()
            agent.stderr.close()
            self.assertGreaterEqual(log.count("the Matrix bridge exited (1), restarting"), 1)

    def test_run_restarts_the_wake_command_and_sends_its_wake(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # The first run fails, the second wakes the session with "exit", and later ones wait.
            waker = Path(tmp) / "wake"
            waker.write_text(
                "#!/bin/sh\n"
                f"cd {tmp}\n"
                "[ -e failed ] || { touch failed; exit 1; }\n"
                "[ -e woken ] || { touch woken; printf 'Claude-Supervisor-Wake: 1\\nexit\\n' >&2; exit 2; }\n"
                "exec sleep 60\n"
            )
            waker.chmod(0o755)
            agent = self.start(tmp, CLAUDE_SUPERVISOR_WAKE=str(waker))
            self.assertEqual(agent.wait(20), 3)
            assert agent.stderr is not None  # stderr=PIPE
            log = agent.stderr.read()
            agent.stderr.close()
            self.assertEqual(log.count("the wake command exited (1), restarting"), 1)

    def test_run_sends_only_a_marked_wake(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # A usage error, an argparse error and a bare "exit" all exit 2 as a wake does, without
            # the mark; none may reach the session. The fourth run wakes it with "exit" for real,
            # after a log line of its own, which is logged and not sent.
            waker = Path(tmp) / "wake"
            waker.write_text(
                "#!/bin/sh\n"
                f"cd {tmp}\n"
                "[ -e usage ] || { touch usage; printf 'usage: exit\\n' >&2; exit 2; }\n"
                "[ -e error ] || { touch error; printf 'exit\\nexit: error: arguments are required\\n' >&2;"
                " exit 2; }\n"
                "[ -e bare ] || { touch bare; echo exit >&2; exit 2; }\n"
                "[ -e woken ] || { touch woken;"
                " printf 'rejoin refused\\nClaude-Supervisor-Wake: 1\\nexit\\n' >&2; exit 2; }\n"
                "exec sleep 60\n"
            )
            waker.chmod(0o755)
            agent = self.start(tmp, CLAUDE_SUPERVISOR_WAKE=str(waker))
            self.assertEqual(agent.wait(40), 3)
            assert agent.stderr is not None  # stderr=PIPE
            log = agent.stderr.read()
            agent.stderr.close()
            self.assertEqual(log.count("the wake command exited 2 without a wake"), 3)
            self.assertIn("the wake command said: usage: exit", log)
            self.assertIn("the wake command said: rejoin refused", log)
            self.assertTrue((Path(tmp) / "woken").exists())

    def test_status_without_claude_exits_1(self) -> None:
        with tempfile.TemporaryDirectory() as empty:
            result = run("status", path=empty)
        self.assertEqual(result.returncode, 1)
        self.assertRegex(result.stdout, r"claude: +not found")


if __name__ == "__main__":
    unittest.main()
