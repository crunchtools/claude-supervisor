# Run it unattended

`claude-supervisor run` holds an interactive Claude Code session in tmux, or in a
pty where tmux 3.2 or later is not installed, and drives it over a local socket (mode 0600, under `$XDG_RUNTIME_DIR/claude-agent`).
Prompts go in; each turn's final answer comes out. `claude-supervisor-matrix` puts
that socket on your phone.

## Why it matters

Headless `claude -p` loses `/compact`, skills and Remote Control. The
supervisor keeps the real session and takes its state from Claude Code's
hooks, not the screen.

## How it works

- Texts sent mid-turn are held and sent as one prompt when the turn ends.
- `!` and unlisted `/` commands are never typed.
- In tmux, the session is on its own server (`tmux -L claude-agent`), so
  `claude-supervisor attach` sizes it to your terminal and Remote Control and the
  Matrix bridge carry on while you watch. In a pty it stays 160×50.
- `/stop [text]` interrupts, then sends `text`.
- Matrix: only senders in `CLAUDE_SUPERVISOR_MATRIX_ALLOW`, only in a one-to-one
  room, checked again before each answer. Plain `http` only to loopback or a private network.
  You get a typing bubble, then the final answer. Notices are ignored.

| Text | Result |
|------|--------|
| `/help` | the command list |
| `/clear` `/compact` `/model` `/effort` `/fast`, the rest in `/help` | run, result texted back |
| `/stop [text]` | interrupt |
| `!…` | refused |
| other `/x` | sent as "Run /x" (skills) |

## Clearing from inside the seat

`claude-supervisor clear` types `/clear`, and nothing else, into the session it
runs beside, and only when it is idle. Inside tmux (`TMUX` and `TMUX_PANE` set) it
is this pane's: through the `run` session when that session holds the pane's tmux
server, else into `$TMUX_PANE` only when the pane is not in copy mode, no spinner
is on screen and the input box is empty. Outside tmux it goes to the `run`
session, which refuses it unless idle with nothing held, and drops it untyped if a
turn starts before it is typed. Exit 0 when typed or accepted, 1 with the reason
on stderr (`in-mode`, `busy`, `not-empty-prompt`, `not idle`, or no session), 2 on
a usage error.

## Example

```console
$ claude-supervisor run -- --permission-mode acceptEdits &
$ claude-supervisor send --wait "Reply with exactly: pong"
pong
$ claude-supervisor status | tail -1
session:               idle, 0 held, pid 4242, tmux -L claude-agent
$ claude-supervisor attach            # read-only; tmux prefix d detaches (Ctrl-] in a pty)
```

| Variable | Meaning |
|----------|---------|
| `CLAUDE_SUPERVISOR_MATRIX_HOMESERVER` | turns the bridge on |
| `CLAUDE_SUPERVISOR_MATRIX_TOKEN_FILE` | the agent user's access token |
| `CLAUDE_SUPERVISOR_MATRIX_ALLOW` | comma-separated senders |
| `CLAUDE_SUPERVISOR_TERMINAL` | `pty` forces the pty; anything else, or unset with tmux 3.2 or later installed, is tmux. Unset, an older tmux is passed over for the pty, with a log line. A tmux that is asked for but older than 3.2, or broken, fails the start with exit 1 |
| `CLAUDE_SUPERVISOR_TMUX_SOCKET`, `CLAUDE_SUPERVISOR_TMUX_SESSION` | the tmux server and session; both default `claude-agent`, the 1.x name, which stays through 2.x so tools that address the pane keep working |
| `CLAUDE_SUPERVISOR_WAKE` | a command `run` keeps running while the session runs, restarting it 5 s after it exits. Exit 2 sends what its stderr says after the line `Claude-Supervisor-Wake: 1` as a prompt, held until the turn ends; anything before that line is logged, and an exit 2 without it (a usage error, a crash) is logged and restarted like any other failure; a wake the session refuses is logged and dropped. For an Ashigaru Desk seat: `/usr/libexec/claude-seat/ashigaru-hook next`. Split as a shell would, but not run by one |
| `CLAUDE_SUPERVISOR_TYPING_QUIET` | seconds, default 30. Nothing held is typed while a person is typing: not until the prompt box is empty and this long has passed since a key from anyone attached (tmux clients; `attach --rw` on a pty). A person's key between a paste and its Enter keeps the Enter: the text is left in the box for them, with a notice |
| `CLAUDE_SUPERVISOR_RESPAWN` | seconds, at least 2; start Claude Code again after it exits, keeping the socket |

## Related

[controls.md](controls.md) · [install.md](install.md)
