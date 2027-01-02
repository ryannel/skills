# Command-line and terminal interfaces

A command-line tool or TUI serves two audiences at once: a human reading a terminal and another program or agent reading pipes, exit codes and flags. Follow Carl Tashian, Ben Firshman et al.'s *Command Line Interface Guidelines* (clig.dev) and POSIX conventions so interactive ergonomics never corrupt scriptability.

## How to approach it

**Separate streams strictly.** Write primary data and machine output to `stdout`, and write progress bars, warnings, prompts and errors to `stderr`. Detect `isatty`: when `stdout` is piped or `--json` / `--plain` is passed, drop spinners, decorative borders, pager launches and ANSI colour codes. Honour `NO_COLOR` and `TERM=dumb` everywhere.

**Predictable flags, precedence and non-interactive safety.** Support `-h` / `--help` with concrete copy-pasteable examples on the root command and every subcommand. Follow standard flag-over-environment-over-config-file-over-default precedence. Never block waiting for interactive `stdin` when input isn't a TTY or when flags can supply the value; fail fast with the missing flag named, and provide `--dry-run` for destructive or external mutations.

**Diagnostic errors and meaningful exit codes.** Return `0` on success and distinct non-zero exit codes for usage mistakes versus runtime failures. Model error messages on Rust and Elm diagnostics: state *what failed*, *what value was received*, *what was expected* and *the exact command or flag to try next*, without dumping a raw stack trace for expected user or network errors.

**Terminal geometry, latency and clean interrupts.** Startup and `--help` should feel instant (`< 100 ms`). Wrap prose and tables cleanly at narrow terminal widths (`COLUMNS=60` to `80`), keep long-running work responsive to `Ctrl-C` (`SIGINT`) by restoring terminal cursor/raw-mode state and cleaning temporary locks, and make retries idempotent. For full-screen TUIs, keep a visible keybinding legend at the edge of the screen and support standard navigation (`↑/↓`, `j/k`, `/`, `q`, `Esc`).

## When these pull apart

Scriptability and stream hygiene beat terminal decoration: a pretty table that breaks `| jq` or hangs waiting for `[y/N]` in CI is broken. Backwards-compatible flags and exit codes beat renaming flags for stylistic tidiness.

## What you can settle, and what needs a person

You can test every `--help` path, invalid-flag exit codes, `stdout` vs. `stderr` separation, `NO_COLOR=1`, piped non-TTY output, `COLUMNS=60` wrapping and `SIGINT` cleanup directly in a shell. Whether subcommand verbs match a newcomer's first guess in a domain workflow benefits from watching a developer try a task cold without reading the source.
