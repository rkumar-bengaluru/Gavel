"""Test only: serves a sandboxed LocalTarget with the in-process path check off (path_check=False), so a test sees
the OS profile's own refusal. Launched by tests/target/conftest.py under sandbox-exec; nothing under gavel/ uses it.
Same arguments as `python -m gavel.target --kind local`."""

import sys

import gavel.target.__main__ as cli
from gavel.target.local import LocalTarget


class _NoCheck(LocalTarget):
    def __init__(self, *args, **kw):
        super().__init__(*args, **kw, path_check=False)


cli.LocalTarget = _NoCheck
cli.main(sys.argv[1:])
