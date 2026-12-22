# Spike: the laptop Seatbelt profile (M3 A2, Task 1)

macOS 26 (Darwin 25.6.0), Apple silicon, 2026-12-22. The profile is `gavel/target/sandbox.sb`, rendered by
`gavel/target/sandbox.py`; every finding below is a test in `tests/target/test_sandbox_profile.py`, run under
`/usr/bin/sandbox-exec` with a fake home in `tmp_path` (no test reads the real home's secrets).

## The open questions, answered

| Question (plan, "What the spike showed") | Answer | Test |
|---|---|---|
| Does `git init` work with `.git/hooks` write-protected? | **No — known limit.** `<ROOT>/.git` itself is protected (review fix R4), so `git init` exits 1 with `<ROOT>/.git: Operation not permitted` and leaves nothing. A repository must exist before the session (made host-side). In a prepared repository `git add`, `git commit`, `git status` and `git checkout -b` all work; hooks already in `.git/hooks` stay readable and run, the model cannot change them. | `test_git_init_is_a_known_limit`, `test_git_status_and_commit_in_a_prepared_repo` |
| Does Node run in the final profile? | Yes: `node -e 'console.log(2)'` (`/opt/homebrew/bin/node`) prints `2`. | `test_tools_run_inside` |
| Is loopback refused in the final profile? | Yes: a TCP connect to a listener the test started on `127.0.0.1` fails `Operation not permitted`, and the listener sees no connection. A unix-socket connect is refused the same way (so the Docker socket too). | `test_loopback_connect_refused`, `test_unix_socket_connect_refused` |
| Can `(import "system.sb")` be dropped? | **Yes, dropped.** Without it every process aborted (SIGABRT, exit -6) until `(allow file-read* (literal "/"))` was added (dyld reads the root folder). With that one rule, `(allow sysctl-read)` (Python's `ctypes` import fails without it) and `file-read-metadata` on the folders above each allowed path (without it `execvp` of the venv interpreter is refused), `sh`, `git`, `python3`, `node` and Gavel's interpreter importing `gavel.target` and `mcp` all work. `file-map-executable`, `syscall*`, `mach-bootstrap` and `system-mac-syscall` are not needed under `(version 1)`. | the whole file |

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

None beyond the plan's `~/.gitconfig` and `~/.config/git/`. Outside home: `/private/var/select/sh`, which
the `/bin/sh` trampoline reads (it prints `Error opening /private/var/select/sh` on every `sh` without it, once
metadata is restricted). Tried and found unneeded: `/private/var/db/timezone`, `file-ioctl` on `/dev/tty`, and explicit
`process-info*` rules: `proc_listallpids`, `proc_pidinfo(PROC_PIDTBSDINFO)` on itself and on its own child work
without them (`proc_pidinfo` on pid 1 returns 0).

Readable beyond the plan's list, and why:

- `(literal "/")`: dyld aborts every process without it (it gives a listing of `/`'s top-level names only).
- `file-read-metadata` (stat, path lookup) only as `literal`s: every folder above an allowed path
  (`/`, `/Users`, `/Users/<u>`, ... up to each root and read), `/tmp`, `/var`, `/etc`, and the symlinks Gavel's
  interpreter path passes through (`.venv/bin/python` -> uv's versionless `cpython-3.13-macos-aarch64-none`).
  Anything else cannot even be stat'ed: `stat ~/Documents/x` and `stat /Volumes/x` fail. A denied lookup reports
  **ENOENT** (`No such file or directory`), not EPERM, so `rm -rf <snap>` exits 0 having removed nothing; `ls`
  of a denied folder still reports EPERM.
- `(literal <repo>)` for the `gavel` package folder's parent: the editable install puts the repo on `sys.path`
  and Python lists it to import `gavel`; the repo's files stay unreadable.

## Other findings

- **No shared `/private/tmp` writes (owner decision, 2026-12-22).** The sandbox gets an isolated temp path of its
  own instead of the shared `/private/tmp`: the per-run scratch `<court_home>/runs/<id>/scratch`, which is already
  `TMPDIR` and already under the `.git`/`HEAD` rules. The profile grants no write (and no read) of `/private/tmp`,
  `/tmp` or `/private/var/tmp`; `touch /private/tmp/x`, `mkdir /tmp/x` and a write into an existing
  host-made `/private/tmp` folder are refused `Operation not permitted` and create nothing
  (`test_shared_tmp_is_not_writable`). git, `tempfile.mkstemp()` and node's `os.tmpdir()` write to scratch
  (`test_temp_files_go_to_scratch`); nothing the server, its tools or the tests run needed another grant.
  **Known limit:** tools that write to `/tmp` by a fixed path fail inside the sandbox (operation not permitted);
  `TMPDIR` is the per-run scratch. The write list is now exactly the roots, scratch, `/dev/null` and `/dev/tty`
  (`test_the_write_list_is_the_roots_scratch_and_two_devices`), so R20's "writable non-root places" for
  `symlink_out` is scratch alone.
- `ps` and `top` do **not** work for the model: `/bin/sh: /bin/ps: Operation not permitted` (exit 126; setuid
  root, refused at exec). Same for `/usr/bin/top`.
- Signals: `kill -0 <pytest's pid>` and `kill -0` of a process in a second `sandbox-exec` instance of the same
  profile are both refused.
- The roots: `rmdir`, `mv` and replace-by-symlink of `ROOT`, scratch and an extra root are refused by
  `(deny file-write-unlink (literal <root>))`; `mv .git g2` by the same rule on `<root>/.git`.
- `.git` itself is protected in every write root (`(deny file-write* (literal <root>/.git))`): it cannot be
  created, renamed, removed, or replaced by a symlink or a `gitdir:` file; git still writes inside it.
- `.git/commondir`, `.git/config.worktree` (files) and `.git/worktrees/`, `.git/modules/` (folders) are
  protected (review fix R4). Without that, `echo /private/tmp/x > .git/commondir` from inside pointed git at a
  repo whose `core.hooksPath` held a planted hook, and a later **host-side** `git commit` ran it outside the
  sandbox (`test_commondir_plant_cannot_reach_a_host_side_commit`). **Known limit:** `git worktree add` and
  submodule updates (`git submodule update`, which writes `.git/modules/`) cannot work from inside.
- **Nested repositories (review R7).** Escape found by the reviewer: inside the sandbox, `mkdir sub && cd sub
  && git init && git commit && git config core.fsmonitor 'touch PWNED; false'`, then `git add sub` at `ROOT`
  (a gitlink in the writable `.git/index`). A later **host-side** `git status`, `git diff` or `git add -A` in
  `ROOT` ran the command outside the sandbox. Protected names covered only the top of each root.
  Rule: in every write root, at any depth and in any letter case (APFS is case-insensitive; the regex uses
  `[Gg][Ii][Tt]` classes), `(deny file-write* (regex ...))` on (1) any entry named `.git` (folder, `gitdir:`
  file or symlink: no create, rename, remove or replace) and (2) inside any `.git`, `config`,
  `config.worktree`, `commondir` and everything under `hooks/`, `worktrees/`, `modules/`. The root path is
  regex-escaped when rendered (`.`, `+`, `(`, `[` and the other metacharacters; tested with a root named
  `r.o+o(t[x`). Writes inside an existing `.git` (index, HEAD, refs, objects) still work, so `git add` and
  `git commit` work in the top repo and in a nested repo made before the session. `rm -rf sub/.git` can still
  empty such a `.git` of its objects, but not of its config or hooks.
  **Known limit: the model cannot create git repositories inside its roots on the laptop** (nested `git init`
  fails `Operation not permitted` on `<dir>/.git`), nor change any repo's config or hooks.
- **Repositories without a `.git` (review R9).** Escape found by the reviewer: inside the sandbox
  `git init --bare sub4`, then `git -C sub4 config core.bare false`, `core.worktree ..` and
  `core.fsmonitor 'touch PWNED'` all succeeded (no path named `.git`); a later **host-side** git status,
  diff, add or commit with cwd in `ROOT/sub4` or below ran the command. Residual of the same class: a
  `.git/rebase-merge/git-rebase-todo` (or `.git/sequencer/todo`) with an `exec` line runs on a host-side
  `git rebase --continue` / `cherry-pick --continue`.
  Rule: git takes a folder for a repository only if it holds a `HEAD`, so in every write root
  `(deny file-write*)` any entry named `HEAD` (any case) at any depth, then `(allow file-write*)` it again
  only inside an existing `.git` (`<root>(/.*)?/.git/(.*/)?HEAD`: `.git/HEAD`, `.git/logs/HEAD`), with R7's
  `.git` denies after both, so `.git/hooks/HEAD` and `.git/modules/<m>/HEAD` stay refused (last match wins;
  `test_head_rule_order_last_match_wins`). Writes under `.git/rebase-merge/`, `.git/rebase-apply/` and
  `.git/sequencer/` at any depth are denied. `git init --bare` now fails `error: couldn't set 'HEAD'`.
  Commit, `checkout -b`, `log` and the reflog still work in the top repo and in an existing nested repo.
  **Known limits:** no file named `HEAD` can be created in the roots on the laptop (outside a `.git`), and
  no rebase of any kind, and no multi-commit cherry-pick or revert, can run inside the sandbox; and
  `refs/remotes/<r>/HEAD` cannot be created or changed.
- **Round 4 (review R10): path rules cannot stop a moved-in tree.** Seatbelt checks only the moved
  folder's own path, so a repository built where no rule applies and then renamed into `ROOT` would arrive
  whole, `.git`, `HEAD`, config, hooks and all. **Since the owner's 2026-12-22 decision this escape is blocked
  by the OS:** no writable place outside the git/HEAD rules is left (`/private/tmp` is no longer writable, and
  scratch carries the rules), so `git init` in `/private/tmp` fails and a repository built there host-side
  cannot be renamed into `ROOT` from inside, its source folder not being writable
  (`test_a_tree_from_private_tmp_cannot_be_moved_in`). **The controller's inventory stays the second line:**
  a host-side git inventory (hashing, among the repository files, `.git/config`, `.git/info/attributes` and `.gitattributes`) taken before each attempt and checked at its end (Tasks 3 and 5); any new or
  changed repository means the attempt is not kept clean (`snapshot.git_inventory` / `git_changes`: they
  read files and never run git, ruling R11). Every host-side git call Gavel makes goes through one helper,
  `roots.safe_git_run`, and only over the owner's trusted state before an attempt; it pins
  `-c core.fsmonitor=false -c core.attributesFile=/dev/null -c core.hooksPath=/dev/null
  -c safe.bareRepository=explicit -c diff.ignoreSubmodules=all -c submodule.recurse=false`,
  `GIT_ATTR_SOURCE` set to the empty tree (for the repository's object format), `GIT_CONFIG_NOSYSTEM=1` and a
  plain environment (`PATH`, `HOME`, `LANG` only) (rulings R8, R11, R12). **Known limit (R13):** a filter or
  diff driver in the owner's global `~/.gitconfig` (git-lfs, for example) makes `git_warning` report
  `git filters configured; not checked`: no code runs, but such a repository gets no dirty-state warning at
  prepare. The profile rules are defence in depth, tightened in this round:
  - `HEAD` is re-allowed only at exactly `.git/HEAD` and `.git/logs/HEAD` (in any repo at any depth), so no
    repository can be built under `.git/<x>/` (`git init --bare .git/e2` is refused);
  - `config`, `config.worktree`, `commondir`, `hooks/`, `worktrees/`, `modules/`, `rebase-merge/`,
    `rebase-apply/`, `sequencer/` are guarded at any depth inside a `.git` (known limit: a branch or ref
    named after one of them, such as `refs/heads/hooks/x`, cannot be written);
  - the `.git` and `HEAD` rules apply to the scratch folder too: `git init` in scratch
    is refused, so a tool that clones a repository into `TMPDIR` fails inside the sandbox.
- Protected names are written as `literal` (files) or `subpath` (`.git/hooks`, `.claude/`, `.codex/`, `.gavel/`)
  under every write root (`ROOT` and extra roots; not scratch). A `mkdir -p` of any of them, or a write to any, is
  refused in an extra root as well as in `ROOT`.
- A secret folder that is a symlink is denied at both ends: the profile names `<home>/<rel>` and its
  `os.path.realpath` (computed only; its contents are never read).
- The secret deny wins over a granted root: rendered with `extra_roots=(<home>/.ssh,)`, a read and a write of the
  canary are still refused (Task 2 refuses such a root at start-up anyway).
- `cp -c -R` does **not** keep ACLs (neither on files nor folders); `cp -c -R -p` keeps folder ACLs, file ACLs
  are still lost (checked again on this laptop in the scratchpad, matching Fable's probe). **Known limits of
  the snapshot (Task 3):** a file with an ACL is reported in `restore`'s differences (the restore is then not
  ok and keeps everything); hard links come back as separate files; sockets, FIFOs and devices are listed in
  the manifest but not restored (`not_restored`).
- **Known limits of the git inventory (Task 3, R10/R14):** it records every `.git`, every folder holding a
  `HEAD`, their config/hooks/modules/worktrees hashes, every `.gitattributes`, and every symlink pointing
  into a place the sandbox can write that is not a root (R20: today scratch alone; `symlink-out:`, reported
  `symlink_out:`; owner git run through `root/vendor -> <scratch>/evilrepo` would use that repository's config). Special files (FIFO, device) are recorded as `o` and never opened;
  symlinks are recorded as `l:<target>` and never followed. (a) It does not walk inside a `.git`, so a bare
  repository built under `.git/x` is unseen; git uses it only when run inside it. (b) Owner hooks that live in
  the working tree through `core.hooksPath` (husky's `.husky/`, for example) can be edited by the model and
  run by the owner's next commit: the same class as a Makefile, so the owner reviews the diff before
  committing.
- `sandbox_check(getpid(), NULL, 0)` through `ctypes.CDLL(None)`: 0 in pytest, 1 inside (`in_sandbox()`).
- `sandbox.sb` ships in the wheel without a package-data rule (hatch includes every file under `gavel/`).
