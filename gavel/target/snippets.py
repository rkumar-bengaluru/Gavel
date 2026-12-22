"""Fixed target-side POSIX sh scripts and their status parser.

Each runs as ["/bin/sh", "-c", SNIPPET, "gavel", <path>, <args...>]: paths only as positional parameters, content
only over stdin. Each prints one status line, `ok <fields>` or `err <code> <detail>`, then its payload. Assumes a
Linux target with GNU coreutils (plan assumption 6); check-then-act races are accepted there (assumption 7).
"""

from __future__ import annotations

from gavel.target.base import ERROR_CODES, TargetError

# C locale: error messages (no_space) and df's header are matched as English; err CODE DETAIL; dir_of keeps a trailing newline in a folder name; parent_ok: the nearest existing ancestor
# must be a folder, else a component in the way is not one.
_PRE = r"""
export LC_ALL=C
err() { printf 'err %s %s\n' "$1" "$2"; exit 0; }
dir_of() { d=$(dirname -- "$1"; echo x); d=${d%??}; }
parent_ok() {
  dir_of "$1"
  while [ ! -e "$d" ] && [ ! -L "$d" ]; do dir_of "$d"; done
  [ -d "$d" ] || err not_a_directory path
  [ -x "$d" ] || err permission_denied path
}
"""
_SYMLINK = '[ -L "$1" ] && err symlink_refused path\n'
_EXISTS = '[ -e "$1" ] || { parent_ok "$1"; err not_found path; }\n'
_FILE = '[ -d "$1" ] && err is_directory path\n'
_READABLE = '[ -r "$1" ] || err permission_denied path\n'
_SIZE = 's=$(stat -c %s -- "$1") || err io_error stat\n'

READ = _PRE + _SYMLINK + _EXISTS + _FILE + _READABLE + _SIZE + r"""
printf 'ok %s\n' "$s"
exec head -c $(( $2 + 1 )) -- "$1"
"""

# ok <size> <total lines> <binary 0|1>; no payload for a binary file
READ_LINES = _PRE + _SYMLINK + _EXISTS + _FILE + _READABLE + _SIZE + r"""
n=$(awk 'END { print NR }' < "$1") || err io_error count
b=0
[ "$(head -c 8192 -- "$1" | tr -dc '\000' | wc -c)" -gt 0 ] && b=1
printf 'ok %s %s %s\n' "$s" "$n" "$b"
[ "$b" = 1 ] && exit 0
tail -n +"$2" -- "$1" | head -n "$3" | head -c $(( $4 + 1 ))
"""

# ok <created 0|1> <dropped,... or ->; the temp file is removed on any failure or signal
WRITE = _PRE + _SYMLINK + r"""
[ -d "$1" ] && err is_directory path
created=1
dropped=
if [ -e "$1" ]; then
  [ -w "$1" ] || err permission_denied path
  created=0
  [ "$(stat -c %u:%g -- "$1")" = "$(id -u):$(id -g)" ] || dropped=owner
  [ "$(stat -c %h -- "$1")" -gt 1 ] && dropped=${dropped:+$dropped,}hardlink
fi
dir_of "$1"
dir=$d
mkdir -p -- "$dir" 2>/dev/null || { parent_ok "$1"; err io_error mkdir; }
t=
trap 'rm -f -- "$t"' EXIT
trap 'rm -f -- "$t"; exit 1' HUP INT PIPE TERM
t=$(mktemp -- "$dir/.gavel.XXXXXXXX") || { [ -w "$dir" ] || err permission_denied path; err io_error mktemp; }
if ! e=$(cat 2>&1 >"$t"); then
  case $e in *"No space left"*) err no_space path ;; esac
  err io_error write
fi
[ "$(wc -c < "$t")" -eq "$2" ] || err io_error "short stdin"
if [ "$created" = 0 ]; then
  chmod --reference="$1" -- "$t" || err io_error chmod
else
  chmod "$(printf %o $(( 0666 & ~0$(umask) )))" -- "$t" || err io_error chmod
fi
sync -- "$t" || err io_error fsync
mv -fT -- "$t" "$1" || err io_error rename
t=
sync -- "$dir" || err io_error fsync
printf 'ok %s %s\n' "$created" "${dropped:--}"
"""

# payload: '%y %s %f\0' per entry
LIST_DIR = _PRE + _SYMLINK + _EXISTS + r"""
[ -d "$1" ] || err not_a_directory path
[ -r "$1" ] && [ -x "$1" ] || err permission_denied path
p=$1
case $p in -*) p=./$p ;; esac
printf 'ok\n'
exec find "$p" -mindepth 1 -maxdepth 1 -printf '%y %s %f\0'
"""

# payload: '%F|%s|%a|%Y'; a symlink is reported (as "symbolic link"), not refused
STAT = _PRE + r"""
if [ ! -L "$1" ]; then
""" + _EXISTS + _READABLE + r"""
fi
printf 'ok\n'
exec stat -c '%F|%s|%a|%Y' -- "$1"
"""

# payload: df's header line, then 'size used avail' in bytes
DISK_FREE = _PRE + _SYMLINK + _EXISTS + _READABLE + r"""
printf 'ok\n'
exec df -B1 --output=size,used,avail -- "$1"
"""


def parse_status(stdout: bytes) -> tuple[str, list[str], bytes]:
    """("ok", fields, payload) or ("err", [code, detail], payload); an unparseable answer is io_error."""
    line, sep, payload = stdout.partition(b"\n")
    words = line.decode("utf-8", "replace").split(" ")
    if sep and words[0] == "ok":
        return "ok", [w for w in words[1:] if w], payload
    if sep and words[0] == "err" and len(words) >= 2 and words[1] in ERROR_CODES:
        return "err", [words[1], " ".join(words[2:])], payload
    raise TargetError("io_error", f"unparseable target answer: {line[:200]!r}")
