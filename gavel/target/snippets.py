"""Fixed target-side POSIX sh scripts and their status parser.

Each runs as ["/bin/sh", "-c", SNIPPET, "gavel", <path>, <args...>]: paths only as positional parameters, content
only over stdin. Each prints one status line, `ok <fields>` or `err <code> <detail>`, then its payload. Assumes a
Linux target with GNU coreutils (plan assumption 6); check-then-act races are accepted there (assumption 7).
"""

from __future__ import annotations

from gavel.target.base import ERROR_CODES, KEEP_BYTES, TargetError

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
_REGULAR = '[ -f "$1" ] || err bad_arg "not a regular file"\n'
_SIZE = 's=$(stat -c %s -- "$1") || err io_error stat\n'

READ = _PRE + _SYMLINK + _EXISTS + _FILE + _READABLE + _REGULAR + _SIZE + r"""
printf 'ok %s\n' "$s"
exec head -c $(( $2 + 1 )) -- "$1"
"""

# ok <size> <total lines> <binary 0|1>; no payload for a binary file
READ_LINES = _PRE + _SYMLINK + _EXISTS + _FILE + _READABLE + _REGULAR + _SIZE + r"""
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


# payload: the physical path, then one newline (the caller trims it; a name may itself end in a newline)
REALPATH = _PRE + _EXISTS + r"""
printf 'ok\n'
exec realpath -e -- "$1"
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

# Shared by the shell wrapper (cwd.py), REAP and KILL; POSIX sh, also valid bash 3.2. `__g_st PID` reads
# /proc/PID/stat: state, ppid and start time come from the text after the last `)` (a comm may hold spaces).
PROC_STAT = r"""
__g_st() {
  __g_l=; read -r __g_l 2>/dev/null </proc/$1/stat || return 1
  __g_C=${__g_l#*\(}; __g_C=${__g_C%\)*}
  case $__g_C in *"
"*) __g_C='?' ;; esac
  set -f; set -- ${__g_l##*\)}; set +f
  __g_S=$1 __g_P=$2 __g_T=${20}
}
# `__g_ours PID`: is PID this call's? Its ppid chain reaches OUTER ($__g_o) or the top (an orphan or setsid
# escapee): yes; it meets a `pid start` listed in $__g_b (the call's `before`): no, it is an earlier job's.
__g_ours() {
  __g_q=$1
  [ "$__g_q" = "$__g_o" ] && return 0
  while :; do
    __g_st "$__g_q" || return 0
    case $__g_b in *"
$__g_q $__g_T
"*) return 1 ;; esac
    __g_q=$__g_P
    [ "$__g_q" = "$__g_o" ] || [ "$__g_q" -le 1 ] && return 0
  done
}
# `__g_under PID`: PID or one of its ancestors is a `pid start` listed in $__g_k.
__g_under() {
  __g_q=$1
  while [ "$__g_q" -gt 1 ]; do
    __g_st "$__g_q" || return 1
    case $__g_k in *"
$__g_q $__g_T
"*) return 0 ;; esac
    __g_q=$__g_P
  done
  return 1
}
"""

# `__g_emit NAME FILE`: `NAME <size>` then the whole file when size <= 2*K, else its first and last K bytes.
EMIT_STREAM = r"""
__g_emit() {
  __g_n=0; [ -f "$2" ] && __g_n=$(( $(wc -c <"$2") ))
  printf '%s %s\n' "$1" "$__g_n"
  if [ "$__g_n" -le {K2} ]; then [ "$__g_n" -gt 0 ] && head -c "$__g_n" "$2"
  else head -c {K} "$2"; tail -c {K} "$2"; fi
}
""".replace("{K2}", str(2 * KEEP_BYTES)).replace("{K}", str(KEEP_BYTES))

# TERM then, after up to 2 s, KILL every process `__g_pick SIG "$@"` selects (it sets __g_n to the number hit).
_TERM_THEN_KILL = r"""
__g_pick TERM "$@"
__g_i=0
while [ "$__g_i" -lt 20 ]; do __g_pick 0 "$@"; [ "$__g_n" = 0 ] && break; sleep 0.1; __g_i=$((__g_i + 1)); done
[ "$__g_n" = 0 ] || __g_pick KILL "$@"
"""

# $1 call_id, $2 scratch. Prints the call's streams as the wrapper would, kills every process that is this call's
# (`__g_ours`, against the call's `before` list) other than PID 1 and this snippet's ancestry, then removes the
# folder. With no whole `before` file (no last line `end`: the call died before writing it) it kills nothing.
REAP = PROC_STAT + EMIT_STREAM + r"""
d=$2/.gavel-$1
__g_emit out "$d/out"
__g_emit err "$d/err"
if [ "$(tail -n 1 "$d/before" 2>/dev/null)" = end ]; then
  __g_b="
$(cat "$d/before")
"
  __g_o=$(cat "$d/outer")
  a=" 1 $$ "; p=$$
  while __g_st "$p" && [ "$__g_P" -gt 1 ]; do a="$a$__g_P "; p=$__g_P; done
  __g_pick() {
    __g_n=0
    for f in /proc/[0-9]*; do
      p=${f#/proc/}
      case $a in *" $p "*) continue ;; esac
      __g_st "$p" || continue
      [ "$__g_S" = Z ] && continue
      __g_ours "$p" || continue
      kill -"$1" "$p" 2>/dev/null && __g_n=$((__g_n + 1))
    done
  }
""" + _TERM_THEN_KILL + r"""
fi
rm -rf -- "$d"
"""

# Arguments: pairs `pid start`. Kills each listed pid whose start time still matches (a reused pid is spared) and
# every current descendant of one, so a job's later children do not outlive the session.
KILL = PROC_STAT + r"""
__g_k="
"
while [ $# -ge 2 ]; do __g_k="$__g_k$1 $2
"; shift 2; done
__g_pick() {  # first adds the listed pids' current descendants to the list, then signals each listed pid
  for f in /proc/[0-9]*; do
    p=${f#/proc/}
    [ "$p" = $$ ] && continue
    __g_st "$p" || continue
    [ "$__g_S" = Z ] && continue
    __g_t=$__g_T
    __g_under "$p" || continue
    case $__g_k in *"
$p $__g_t
"*) ;; *) __g_k="$__g_k$p $__g_t
" ;; esac
  done
  __g_n=0; __g_sig=$1
  set -f; set -- $__g_k; set +f
  while [ $# -ge 2 ]; do
    if __g_st "$1" && [ "$__g_S" != Z ] && [ "$__g_T" = "$2" ]; then
      kill -"$__g_sig" "$1" 2>/dev/null && __g_n=$((__g_n + 1))
    fi
    shift 2
  done
}
""" + _TERM_THEN_KILL

# Arguments: pairs `pid start` (the session baseline). Kills every process not listed with its current start time,
# other than PID 1 and this snippet's ancestry.
KILL_ALL_BUT = PROC_STAT + r"""
__g_b="
"
while [ $# -ge 2 ]; do __g_b="$__g_b$1 $2
"; shift 2; done
a=" 1 $$ "; p=$$
while __g_st "$p" && [ "$__g_P" -gt 1 ]; do a="$a$__g_P "; p=$__g_P; done
__g_pick() {
  __g_n=0
  for f in /proc/[0-9]*; do
    p=${f#/proc/}
    case $a in *" $p "*) continue ;; esac
    __g_st "$p" || continue
    [ "$__g_S" = Z ] && continue
    case $__g_b in *"
$p $__g_T
"*) continue ;; esac
    kill -"$1" "$p" 2>/dev/null && __g_n=$((__g_n + 1))
  done
}
""" + _TERM_THEN_KILL
