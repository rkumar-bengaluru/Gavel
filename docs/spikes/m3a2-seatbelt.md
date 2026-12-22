# Spike: the laptop Seatbelt profile (M3 A2, Task 1)

macOS 26 (Darwin 25.6.0), Apple silicon, 2026-12-22. The profile is `gavel/target/sandbox.sb`, rendered by
`gavel/target/sandbox.py`; every finding below is a test in `tests/target/test_sandbox_profile.py`, run under
`/usr/bin/sandbox-exec` with a fake home in `tmp_path` (no test reads the real home's secrets).

## The open questions, answered

| Question (plan, "What the spike showed") | Answer | Test |
|---|---|---|
| Does `git init` work with `.git/hooks` write-protected? | **No — known limit.** `git init` exits 1 with `<ROOT>/.git/hooks/: Operation not permitted` and leaves an empty `.git` folder (no `config`). A repository must exist before the session (made host-side). In a prepared repository `git add`, `git commit`, `git status` and `git checkout -b` all work; hooks already in `.git/hooks` stay readable and run, the model cannot change them. | `test_git_init_is_a_known_limit`, `test_git_status_and_commit_in_a_prepared_repo` |
| Does Node run in the final profile? | Yes: `node -e 'console.log(2)'` (`/opt/homebrew/bin/node`) prints `2`. | `test_tools_run_inside` |
| Is loopback refused in the final profile? | Yes: a TCP connect to a listener the test started on `127.0.0.1` fails `Operation not permitted`, and the listener sees no connection. A unix-socket connect is refused the same way (so the Docker socket too). | `test_loopback_connect_refused`, `test_unix_socket_connect_refused` |
| Can `(import "system.sb")` be dropped? | **Yes, dropped.** Without it every process aborted (SIGABRT, exit -6) until `(allow file-read* (literal "/"))` was added (dyld reads the root folder). With that one rule, `(allow sysctl-read)` (Python's `ctypes` import fails without it) and `(allow file-read-metadata)` (path lookups; without it `execvp` of the venv interpreter is refused), `sh`, `git`, `python3`, `node` and Gavel's interpreter importing `gavel.target` and `mcp` all work. `file-map-executable`, `syscall*`, `mach-bootstrap` and `system-mac-syscall` are not needed under `(version 1)`. | the whole file |

## The final Mach allow-list

**Empty.** The profile has no `(allow mach-lookup ...)` rule at all, no `mach-register`, no `appleevent-send`
(denied explicitly). Nothing in the "working inside" tests needs a Mach service, so LaunchServices, `securityd`
and launchd job submission are unreachable:

- `open -a Calculator`: exit 1, `Unable to find application named 'Calculator'`.
- `security list-keychains`: exit 1, `SecKeychainCopySearchList: One or more parameters passed to a function were not valid.`
- `launchctl submit -l gavel.test.<uuid> -- /usr/bin/true`: exit 1, and `launchctl list gavel.test.<uuid>` outside shows it absent. `launchctl list` inside: exit 1.

`test_profile_text_allows_no_launch_or_keychain_mach_name` checks the rendered text first; the live probes run only
when it holds.

Side effect of no Mach: the user database (`opendirectoryd`) is unreachable, so `id -un` and `whoami` print the
uid (`501`) and `getpwuid` fails (`pwd.getpwuid`, Node's `os.userInfo()`). `HOME` is set, so `~` works. If a tool
later needs the user name, `com.apple.system.opendirectoryd.libinfo` is the entry to add, with a test.

## Config files added to the read allow-list

None beyond the plan's `~/.gitconfig` and `~/.config/git/`. Tried and found unneeded: `/private/var/select/sh`
(the `/bin/sh` trampoline), `/private/var/db/timezone`, `file-ioctl` on `/dev/tty`, and explicit
`process-info*` rules: `proc_listallpids`, `proc_pidinfo(PROC_PIDTBSDINFO)` on itself and on its own child work
without them (`proc_pidinfo` on pid 1 returns 0).

Readable beyond the plan's list, and why:

- `(literal "/")`: dyld aborts every process without it (it gives a listing of `/`'s top-level names only).
- `(allow file-read-metadata)` everywhere: `stat` and path lookups; contents and folder listings stay denied
  (`ls /Volumes`, `cat ~/Documents/x` refused). The secret deny, last, covers metadata too.
- `(literal <repo>)` for the `gavel` package folder's parent: the editable install puts the repo on `sys.path`
  and Python lists it to import `gavel`; the repo's files stay unreadable.

## Other findings

- `ps` and `top` do **not** work for the model: `/bin/sh: /bin/ps: Operation not permitted` (exit 126; setuid
  root, refused at exec). Same for `/usr/bin/top`.
- Signals: `kill -0 <pytest's pid>` and `kill -0` of a process in a second `sandbox-exec` instance of the same
  profile are both refused.
- The roots: `rmdir`, `mv` and replace-by-symlink of `ROOT`, scratch and an extra root are refused by
  `(deny file-write-unlink (literal <root>))`; `mv .git g2` by the same rule on `<root>/.git`.
- Protected names are written as `literal` (files) or `subpath` (`.git/hooks`, `.claude/`, `.codex/`, `.gavel/`)
  under every write root (`ROOT` and extra roots; not scratch). A `mkdir -p` of any of them, or a write to any, is
  refused in an extra root as well as in `ROOT`.
- The secret deny wins over a granted root: rendered with `extra_roots=(<home>/.ssh,)`, a read and a write of the
  canary are still refused (Task 2 refuses such a root at start-up anyway).
- `cp -c -R` does **not** keep ACLs (neither on files nor folders); `cp -c -R -p` keeps folder ACLs, file ACLs
  are still lost (checked again on this laptop in the scratchpad, matching Fable's probe). Task 3 reports them.
- `sandbox_check(getpid(), NULL, 0)` through `ctypes.CDLL(None)`: 0 in pytest, 1 inside (`in_sandbox()`).
- `sandbox.sb` ships in the wheel without a package-data rule (hatch includes every file under `gavel/`).
