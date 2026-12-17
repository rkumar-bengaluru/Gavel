"""The structural floor (design 4.10): refusals no mode, shadow or bench included, can switch off.

Applied unconditionally at tool_batch entry and again on the final call in the innermost dispatch closure
(so transforms and human edits are covered). It is not an interceptor and cannot be shadowed."""

from __future__ import annotations

from typing import TYPE_CHECKING

from gavel.intercept.builtin.manifest_gate import unavailable_text
from gavel.intercept.contract import DispatchRefused
from gavel.policies import list_name
from gavel.tools.host_mode import ARTIFACT_SERVER, ARTIFACT_TOOLS, host_allows, host_args_bad

if TYPE_CHECKING:
    from gavel.intercept.contract import ToolCall
    from gavel.tools.manifest import ToolKey, ToolManifest
    from gavel.tools.registry import ToolRegistry

WILDCARD_CHARS = frozenset("*?[]`")
_WILDCARD_TEXT = "* ? [ ] `"


def _wildcard(arg: str, name: str) -> tuple[str, str]:
    return "wildcard_target", (
        f"Argument '{arg}' of '{name}' must name exactly one service; "
        f"wildcard characters ({_WILDCARD_TEXT}) are not allowed."
    )


def _missing(arg: str, name: str, one_of: list[str]) -> tuple[str, str]:
    """An absent guarded argument is named, not called a wildcard (Owner answer D, P20): the group when it is a one_of
    member, so the model knows which to give."""
    if arg in one_of:
        names = ", ".join(f"'{a}'" for a in sorted(one_of))
        return "missing_argument", f"One of the arguments {names} of '{name}' is required and was not given."
    return "missing_argument", (
        f"Argument '{arg}' of '{name}' is required and was not given; name exactly one service."
    )


def _other_member_present(arg: str, one_of: list[str], args: dict) -> bool:
    return any(o != arg and o in args for o in one_of)


def shown_ascii(text: str) -> str:
    """Machine- or model-supplied text as printable ASCII: anything else (control, bidi, non-ASCII) becomes "?"."""
    return "".join(c if 0x20 <= ord(c) <= 0x7E else "?" for c in text)


def _read_only_host(call: ToolCall, key: ToolKey | None, manifest: ToolManifest | None) -> tuple[str, str] | None:
    """Locks 2 and 5 (M4a C2): in read-only host mode, a call host_allows rejects, then one whose arguments could
    leave WAM's PowerShell quoting (every tool but the two local artifact tools)."""
    name = call.shown  # the texts name the tool as the model called it (D7)
    if key is None:  # unknown here (a misspelled read, say): refused all the same, but not called a mutation
        return "read_only_host", f"Tool '{shown_ascii(name)}' is not available here; Gavel is in read-only mode on this machine."
    if not host_allows(key, manifest):
        return "read_only_host", (
            f"Gavel is in read-only mode on this machine; '{shown_ascii(name)}' changes the system and cannot run here."
        )
    if key[0] == ARTIFACT_SERVER and key[1] in ARTIFACT_TOOLS:
        return None
    if (arg := host_args_bad(call.args)) is not None:
        return "read_only_host_arg", (
            f"Gavel is in read-only mode on this machine; argument '{shown_ascii(arg)}' of '{name}' contains characters "
            "Gavel will not pass to PowerShell here (quotes, $, backtick or non-ASCII)."
        )
    return None


def _unsafe_arg(call: ToolCall, key: ToolKey | None, registry: ToolRegistry) -> tuple[str, str] | None:
    """Lock 5 by impl (D24'): a call to a server whose impl is argument-guarded (registry.arg_guarded), in every
    mode, whose arguments could leave WAM's PowerShell quoting. In read-only host mode the reason stays
    read_only_host_arg (the read-only check above already gives it for these servers); otherwise unsafe_arg."""
    if key is None or key[0] not in registry.arg_guarded or (arg := host_args_bad(call.args)) is None:
        return None
    return "read_only_host_arg" if registry.read_only_host else "unsafe_arg", (
        f"Argument '{shown_ascii(arg)}' of '{shown_ascii(call.shown)}' contains characters Gavel will not pass to "
        "windows-admin-mcp (quotes, $, backtick or non-ASCII).")


def check_harness_read(registry: ToolRegistry, key: ToolKey, args: object) -> None:
    """Locks 2 and 5 for a harness read (M4a C2: "harness reads included"), before the Dispatcher's Lock 3: in
    read-only host mode, raise DispatchRefused for a read host_allows rejects or arguments Lock 5 rejects; in any
    mode, unsafe_arg for a read of an argument-guarded server with such arguments (D24')."""
    if registry.read_only_host:
        if not host_allows(key, registry.manifest(key)):
            raise DispatchRefused("read_only_host")
        if host_args_bad(args) is not None:
            raise DispatchRefused("read_only_host_arg")
    if key[0] in registry.arg_guarded and host_args_bad(args) is not None:
        raise DispatchRefused("unsafe_arg")


def floor_refusal(call: ToolCall, registry: ToolRegistry, *, visible_only: bool = True) -> tuple[str, str] | None:
    """(reason, model_message) if the call must not dispatch, else None. visible_only=False skips only the
    visibility half of the first check (harness rollback actions); an unknown tool is still refused. In read-only
    host mode Locks 2 and 5 come first, so even an unknown or unpinned tool is refused as read_only_host. A tool
    whose manifest declares a field no interceptor in the chain enforces (C11, D26), or one awaiting VM proof (D14),
    is refused either way (resolve() already drops it)."""
    name, shown = call.name, call.shown  # resolved by its own name; named in a text as the model called it (D7)
    if visible_only:
        resolved = registry.resolve(name)
        key = resolved[0] if resolved is not None else None
    else:
        key = (call.server, name) if (call.server, name) in registry.definitions else None
    manifest = registry.manifest(key) if key is not None else None
    if registry.read_only_host and (refusal := _read_only_host(call, key, manifest)) is not None:
        return refusal
    if (refusal := _unsafe_arg(call, key, registry)) is not None:  # Lock 5 by impl, every mode (D24')
        return refusal
    if key is None or manifest is None or not registry.available(key):  # C11, D14, D26
        return "tool_not_available", unavailable_text(registry, shown)
    if registry.pin_status(key) != "ok":
        return "tool_definition_changed", (
            f"Tool '{shown}' changed since it was reviewed; it cannot be called until the owner re-pins it."
        )
    policy = manifest.args_policy
    guarded = [a for a, p in policy.items() if p.no_wildcards or p.deny is not None]
    one_of = manifest.args_rules.one_of if manifest.args_rules is not None else []
    for arg in guarded:  # fail closed: a guarded arg must be present, spelled exactly, a plain ASCII string
        v = call.args.get(arg)
        if arg not in call.args and arg in one_of and _other_member_present(arg, one_of, call.args):
            if any(k.casefold() == arg.casefold() for k in call.args):
                return _wildcard(arg, shown)  # a respelled key is not "absent"
            continue  # D6: an absent one_of member is skipped only while another member is present
        if arg not in call.args and not {k.casefold() for k in call.args} & {o.casefold() for o in (one_of if arg in one_of else [arg])}:
            return _missing(arg, shown, one_of)  # absent, and not merely respelled
        if (
            arg not in call.args
            or any(k != arg and k.casefold() == arg.casefold() for k in call.args)
            or not isinstance(v, str)
            or not v.isascii()  # casefold() does not equal upper() for e.g. dotless i
        ):
            return _wildcard(arg, shown)
    guarded = [a for a in guarded if a in call.args]  # every guard still applies to an argument that is present
    for arg in guarded:
        v = call.args[arg]
        if policy[arg].no_wildcards and WILDCARD_CHARS & set(v):
            return _wildcard(arg, shown)
    for arg in guarded:
        ref = policy[arg].deny
        if ref is not None and _protected(call.args[arg], ref, registry):
            v = call.args[arg]
            return "critical_target", f"'{v}' is a protected system service; Gavel will not run '{shown}' on it."
    return None


def _protected(value: str, ref: str, registry: ToolRegistry) -> bool:
    return value.strip().casefold() in registry.lists.folded(list_name(ref) or "")  # unknown lists never get past construction
