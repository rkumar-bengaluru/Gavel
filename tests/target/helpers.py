"""Test helpers shared by test_cwd.py and test_tools.py."""

_LIST = 'cd /proc && for p in [0-9]*; do cat "$p/cmdline" 2>/dev/null; echo; done'


async def _alive(target, name: str) -> int:
    """How many processes have exactly `name` as their command line (docker by /proc, local by ps)."""
    if target.kind == "docker":
        r = await target.exec(["/bin/sh", "-c", _LIST], cwd="/", timeout_s=10, keep_bytes=4 * 1024 * 1024)
        lines = [line.rstrip(b"\0").replace(b"\0", b" ") for line in r.stdout.head.split(b"\n")]
    else:
        r = await target.exec(["ps", "-A", "-o", "command="], cwd="/", timeout_s=10, keep_bytes=4 * 1024 * 1024)
        lines = [line.strip() for line in r.stdout.head.split(b"\n")]
    return lines.count(name.encode())


def _wrapper_output(*, out: bytes = b"", err: bytes = b"", survivors: list[str] = (), folder_lines: list[str] = (),
                    done: int | None = 0) -> bytes:
    """A well-formed wrapper answer: streams with sizes, survivor lines, folder lines, then `done`."""
    text = b"out %d\n%s" % (len(out), out) + b"err %d\n%s" % (len(err), err)
    text += b"".join(b"s %s\n" % s.encode() for s in survivors)
    text += b"".join(b"\n" + f.encode() for f in folder_lines)
    return text + (b"\ndone %d\n" % done if done is not None else b"")
