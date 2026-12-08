# Gavel design documents

| Document | Status | Summary |
|---|---|---|
| [gavel-design.md](gavel-design.md) | v0.1, draft for review (2026-12-08) | First full design: goals and USP, architecture, event log, interceptor contract, tool manifests for windows-admin-mcp, the safe-change loop, tool interface, context, control loop, security and governance, evaluation and replay, reuse of the silent-tool-fault-recovery code, package layout, phased build plan, open decisions and risks |

How to review:

1. Read section 1 (goals and USP) and section 14 (build plan) first.
2. Decide the items in section 15 (open questions). Each has a proposed default.
3. Sections 4–6 (interceptor contract, tool manifest, safe-change loop) are the core of the design and the part most worth challenging.

Inputs the design is built from:

- `../../reports/Agent harness landscape and gaps.md`
- `../../reports/Gavel fault recovery and governance.md`
- `../../research_notes/` (layer notes and the windows-admin-mcp audit)
- the paper repo `C:\2026\rkumar\silent-tool-fault-recovery`

Paper-derived features cite arXiv ids; `[unverified]` marks are carried over from the research notes.
