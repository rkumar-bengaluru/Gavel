from __future__ import annotations

import json

from gavel.models.base import ToolCallReq


def parse_tool_call(cid: str, name: str, args: object) -> ToolCallReq:
    """Build a ToolCallReq from provider arguments (JSON string or already-decoded object)."""
    if isinstance(args, str):
        try:
            parsed = json.loads(args)
        except json.JSONDecodeError as e:
            return ToolCallReq(id=cid, name=name, args=None, raw_args=args, parse_error=str(e))
        if not isinstance(parsed, dict):
            return ToolCallReq(id=cid, name=name, args=None, raw_args=args, parse_error="arguments not an object")
        return ToolCallReq(id=cid, name=name, args=parsed)
    return ToolCallReq(id=cid, name=name, args=args if isinstance(args, dict) else {})
