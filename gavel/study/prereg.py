"""Pre-registration (M6 D15; F8, F10, F11; Owner answer B): `docs/prereg/<id>.yaml` and the refusals that keep a
study honest. `check_runnable` returns every refusal ("<code>: <why>"); an empty list means `gavel bench run` may
start. The split rules: only a final experiment (go/no-go, overlay promotion) reads `heldout`, and a final reads only
`heldout`; each split has its own seed range; a final runs once (its FINAL.lock, taken by the runner)."""

from __future__ import annotations

import hashlib
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from gavel.models.profiles import apply_overrides, load_profile
from gavel.study import golden
from gavel.study.golden import GoldenError, GoldenTask
from gavel.study.power import Pilot, prereg_mdes
from gavel.tools.lint import declared_overlays

EXPERIMENTS = ("pilot", "completeness", "primary_2x2", "nested", "go_no_go", "overlay_promotion")
FINAL_EXPERIMENTS = frozenset({"go_no_go", "overlay_promotion"})
NO_MDE_EXPERIMENTS = frozenset({"pilot", "completeness"})  # D3: they estimate or measure, so no MDE is stated
SPLITS = ("dev", "heldout", "all")
SEED_RANGES = {"dev": (0, 1_000_000), "heldout": (1_000_000, 2_000_000)}
LOCK = "FINAL.lock"
OVERLAY = "overlay"  # M6b D6: an arm's description overlay; not a profile field
READ_PATHS = ("gavel", "docs/prereg")  # what a study run loads from the checkout: untracked files there are refused
MDE_TOLERANCE = 1e-9
_REQUIRED = {"id", "experiment", "profile", "arms", "split", "k", "seed_base", "budgets", "primary_metric",
             "primary_contrast", "alpha", "power", "owner_approved"}
_OPTIONAL = {"pilot", "max_mde", "mde", "mde_interaction", "tasks", "impl"}  # the first three: required unless NO_MDE
_PILOT = {"sd_between", "sd_within", "k", "sd_between_int", "sd_within_int"}
_BUDGETS = {"tokens", "steps", "parse_failures", "wall_s"}  # every one is recorded (D3); wall_s absent: unbounded (I2)
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_ARM = re.compile(r"[A-Za-z0-9_]+")


class PreregError(ValueError):
    """A prereg file that is not well formed."""


class PreregRefused(Exception):
    """A refusal raised by the runner (`code: why`)."""

    def __init__(self, code: str, why: str) -> None:
        super().__init__(f"{code}: {why}")
        self.code = code


@dataclass(frozen=True)
class Prereg:
    path: Path
    sha256: str  # of the file's bytes
    doc: dict[str, Any]  # the file as parsed
    id: str
    experiment: str
    profile: str
    arms: dict[str, dict[str, Any]]  # arm name -> profile overrides
    split: str
    k: int
    seed_base: int
    budgets: dict[str, int | float]  # wall_s, when set, in seconds; absent, a bench run has no wall budget
    primary_metric: str
    primary_contrast: str
    alpha: float
    power: float
    owner_approved: str
    pilot: Pilot | None = None  # absent only for a NO_MDE_EXPERIMENTS experiment
    max_mde: float | None = None
    mde: float | None = None
    mde_interaction: float | None = None
    tasks: tuple[str, ...] | None = None  # the golden task ids to run; absent: every task of the split
    impl: str = "winsim"

    @property
    def final(self) -> bool:
        return self.experiment in FINAL_EXPERIMENTS


def _num(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


def _int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _need(ok: bool, why: str) -> None:
    if not ok:
        raise PreregError(why)


def load_prereg(path: Path) -> Prereg:
    """Parse and check the shape of a prereg file. Raises PreregError; whether it may run is check_runnable's."""
    path = Path(path)
    try:
        raw = path.read_bytes()
        doc = yaml.safe_load(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise PreregError(f"{path.name}: unreadable ({exc})") from exc
    _need(isinstance(doc, dict), f"{path.name}: a prereg is a mapping")
    _need(_REQUIRED <= set(doc) <= _REQUIRED | _OPTIONAL,
          f"{path.name}: expected the keys {sorted(_REQUIRED)} and optionally {sorted(_OPTIONAL)}")
    for key in ("id", "profile"):
        _need(isinstance(doc[key], str) and _NAME.fullmatch(doc[key]) is not None,
              f"{key} must be a plain name (letters, digits, '.', '_', '-'), not {doc[key]}")
    _need(doc["experiment"] in EXPERIMENTS, f"experiment must be one of {list(EXPERIMENTS)}")
    _need(doc["split"] in SPLITS, f"split must be one of {list(SPLITS)}")
    arms = doc["arms"]
    _need(isinstance(arms, dict) and bool(arms) and all(isinstance(a, str) and _ARM.fullmatch(a) and isinstance(o, dict)
                                                         for a, o in arms.items()),
          "arms must map arm names (letters, digits, '_') to override mappings")
    _need(not any(a.startswith("_") for a in arms),  # a `_` name under the results dir is bookkeeping (M6b F17)
          "an arm name may not start with '_'")
    _need(_int(doc["k"]) and doc["k"] >= 1, "k must be a positive integer")
    _need(_int(doc["seed_base"]), "seed_base must be an integer")
    budgets = doc["budgets"]
    _need(isinstance(budgets, dict) and "tokens" in budgets and set(budgets) <= _BUDGETS
          and all((_num(v) if k == "wall_s" else _int(v)) and v > 0 for k, v in budgets.items()),
          f"budgets must set tokens and may set {sorted(_BUDGETS)}: positive integers (wall_s: positive seconds)")
    pilot = doc.get("pilot")
    if pilot is not None or doc["experiment"] not in NO_MDE_EXPERIMENTS:
        _need(isinstance(pilot, dict) and set(pilot) == _PILOT and all(_num(v) for v in pilot.values())
              and _int(pilot["k"]), f"pilot must hold exactly {sorted(_PILOT)}, numbers (k an integer)")
    for key in ("alpha", "power"):
        _need(_num(doc[key]) and 0 < doc[key] < 1, f"{key} must be a number between 0 and 1")
    _need(_num(doc.get("max_mde")) or (doc.get("max_mde") is None and doc["experiment"] in NO_MDE_EXPERIMENTS),
          "max_mde must be a number")
    for key in ("mde", "mde_interaction"):
        _need(doc.get(key) is None or _num(doc[key]), f"{key} must be a number")
    _need(isinstance(doc["primary_metric"], str), "primary_metric must be a string")
    contrast = doc["primary_contrast"]
    _need(isinstance(contrast, str) and len(contrast.split("-")) == 2 and all(a in arms for a in contrast.split("-")),
          "primary_contrast must be '<arm>-<arm>' over the prereg's arms")
    _need(doc["owner_approved"] is None or isinstance(doc["owner_approved"], str), "owner_approved must be a string")
    tasks = doc.get("tasks")
    _need(tasks is None or (isinstance(tasks, list) and bool(tasks) and all(isinstance(t, str) for t in tasks)
                            and len(set(tasks)) == len(tasks)), "tasks must be a list of distinct golden task ids")
    _need(isinstance(doc.get("impl", "winsim"), str), "impl must be a string")
    return Prereg(
        path=path, sha256=hashlib.sha256(raw).hexdigest(), doc=doc, id=doc["id"], experiment=doc["experiment"],
        profile=doc["profile"], arms={a: dict(o) for a, o in arms.items()}, split=doc["split"], k=doc["k"],
        seed_base=doc["seed_base"], budgets=dict(budgets), primary_metric=doc["primary_metric"],
        primary_contrast=contrast, alpha=float(doc["alpha"]), power=float(doc["power"]),
        pilot=None if pilot is None else Pilot(**pilot),
        max_mde=None if doc.get("max_mde") is None else float(doc["max_mde"]), owner_approved=doc["owner_approved"] or "",
        mde=None if doc.get("mde") is None else float(doc["mde"]),
        mde_interaction=None if doc.get("mde_interaction") is None else float(doc["mde_interaction"]),
        tasks=None if tasks is None else tuple(tasks), impl=doc.get("impl", "winsim"),
    )


def results_dir(p: Prereg, runs_root: Path) -> Path:
    """runs/study/<prereg id>/: the prereg's results, its FINAL.lock and one runs dir per run."""
    return Path(runs_root) / "study" / p.id


def readable_splits(p: Prereg) -> frozenset[str]:
    """Owner answer B: a final experiment reads heldout only, every other experiment dev only."""
    return frozenset({"heldout"}) if p.final else frozenset({"dev"})


def resolve_tasks(p: Prereg) -> list[GoldenTask]:
    """The golden tasks the prereg runs, in id order. PreregRefused for an unknown id, an unusable golden set, or a
    task whose split the experiment may not read (F10), so a hand-edited task list never leaks heldout."""
    root = golden.GOLDEN_DIR  # read at call time
    try:
        if p.tasks is None:
            tasks = golden.load_golden(None if p.split == "all" else p.split, root=root)
        else:
            known = {t.id: t for t in golden.load_golden("dev", root=root)}
            if set(p.tasks) - set(known):
                known = {t.id: t for t in golden.load_golden(None, root=root)}
            if unknown := sorted(set(p.tasks) - set(known)):
                raise PreregRefused("unknown_task", f"no golden task {', '.join(unknown)}")
            tasks = sorted((known[t] for t in p.tasks), key=lambda t: t.id)
    except GoldenError as exc:
        raise PreregRefused("golden", str(exc)) from exc
    allowed = readable_splits(p)
    if bad := [t.id for t in tasks if t.split not in allowed]:
        raise PreregRefused("task_split", f"a {p.experiment} experiment reads only {'/'.join(sorted(allowed))} tasks, "
                                          f"and {', '.join(bad)} is not one")
    return tasks


def mde_refusals(p: Prereg, n_tasks: int) -> list[str]:
    """The stated MDEs against D15's computation at the prereg's k (F11), and mde against max_mde. A NO_MDE
    experiment (pilot, completeness) has none."""
    if p.experiment in NO_MDE_EXPERIMENTS:
        return []
    if p.pilot is None or p.max_mde is None or p.mde is None or p.mde_interaction is None:
        return ["no_mde: mde and mde_interaction must be stated (gavel bench mde computes them)"]
    try:
        mde, interaction = prereg_mdes(n_tasks, p.pilot, p.k, p.alpha, p.power)
    except ValueError as exc:
        return [f"no_mde: the MDE cannot be computed ({exc})"]
    out = []
    if abs(p.mde - mde) > MDE_TOLERANCE:
        out.append(f"mde_mismatch: stated {p.mde!r}, computed {mde!r} at k={p.k} over {n_tasks} tasks")
    if abs(p.mde_interaction - interaction) > MDE_TOLERANCE:
        out.append(f"mde_interaction_mismatch: stated {p.mde_interaction!r}, computed {interaction!r} at k={p.k}")
    if mde > p.max_mde:
        out.append(f"mde_above_max: mde {mde!r} exceeds max_mde {p.max_mde!r}")
    return out


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", check=False)


def git_head(repo: Path) -> str | None:
    """`git rev-parse HEAD` of the checkout; None when it is not one (M6b D5: prereg.json records it)."""
    head = _git(Path(repo), "rev-parse", "HEAD")
    return (head.stdout.strip() or None) if head.returncode == 0 else None


def _tree_refusals(p: Prereg, repo: Path) -> list[str]:
    """The prereg file and the tracked code must be committed (`git status --porcelain`), and no untracked file may
    sit where a run reads (I3: gavel/, which holds the golden tasks, manifests, profiles and scenarios, and
    docs/prereg/; .gitignore'd files such as __pycache__ stay out)."""
    status = _git(repo, "status", "--porcelain", "--untracked-files=no")
    if status.returncode != 0:
        return [f"dirty_tree: {repo.name or repo} is not a git checkout"]
    out = []
    if status.stdout.strip():
        out.append(f"dirty_tree: tracked files have uncommitted changes ({len(status.stdout.splitlines())})")
    read = _git(repo, "status", "--porcelain", "--untracked-files=all", "--", *READ_PATHS)
    if untracked := [line for line in read.stdout.splitlines() if line.startswith("??")]:
        out.append(f"dirty_tree: untracked files where a run reads ({len(untracked)}; {', '.join(READ_PATHS)})")
    path = p.path.resolve()
    tracked = _git(repo, "ls-files", "--error-unmatch", "--", str(path))
    if tracked.returncode != 0 or _git(repo, "status", "--porcelain", "--", str(path)).stdout.strip():
        out.append(f"dirty_tree: the prereg file {p.path.name} is not committed")
    return out


def split_arm(arm: dict[str, Any]) -> tuple[dict[str, Any], Any]:
    """An arm's profile overrides and its `overlay` (None when absent; M6b D6): the overlay never reaches the profile."""
    return {k: v for k, v in arm.items() if k != OVERLAY}, arm.get(OVERLAY)


def overlay_refusals(p: Prereg) -> list[str]:
    """`unknown_overlay:<arm>:<name>` for each arm whose `overlay` no shipped manifest declares (M6b D6)."""
    declared = declared_overlays()
    return [f"unknown_overlay:{arm}:{o[OVERLAY]}" for arm, o in p.arms.items()
            if OVERLAY in o and not (isinstance(o[OVERLAY], str) and o[OVERLAY] in declared)]


def _arm_refusals(p: Prereg) -> list[str]:
    """Every arm's profile loads with its overrides (its `overlay` removed) and the run seed, sets thinking, and sets
    arg_mode when its format needs it (F8); the provider is ollama (no billed run); its overlay is declared (D6)."""
    try:
        base = load_profile(p.profile)
    except Exception as exc:  # noqa: BLE001 - any failure to load is a refusal, printed escaped
        return [f"profile_error: profile {p.profile} does not load ({exc})"]
    out = [] if base.provider == "ollama" else [f"not_ollama: profile {p.profile} has provider {base.provider}"]
    out += overlay_refusals(p)
    for arm, doc in p.arms.items():
        overrides = {**split_arm(doc)[0], "seed": p.seed_base}
        try:
            raw = apply_overrides(base, overrides)
        except Exception as exc:  # noqa: BLE001
            out.append(f"profile_error: arm {arm}: {exc}")
            continue
        if raw.thinking is None:
            out.append(f"null_arm_field: arm {arm} leaves thinking null")
        if raw.tool_format == "nlt_two_phase" and raw.arg_mode is None:
            out.append(f"null_arm_field: arm {arm} leaves arg_mode null (its format needs it)")
        try:
            load_profile(p.profile, overrides)
        except Exception as exc:  # noqa: BLE001
            out.append(f"profile_error: arm {arm}: {exc}")
    return out


def check_runnable(p: Prereg, *, repo: Path, cache: bool, runs_root: Path, resume: bool = False) -> list[str]:
    """Every reason `gavel bench run` refuses this prereg (D15); empty means runnable. With `resume`, a non-final's
    results dir may hold a first pass (the runner checks it against the record, M6b D5)."""
    out = _tree_refusals(p, Path(repo))
    if not p.owner_approved.strip():
        out.append("unapproved: owner_approved is empty")
    try:
        tasks = resolve_tasks(p)
    except PreregRefused as exc:
        out.append(str(exc))
        tasks = None
    if tasks == []:
        out.append(f"no_tasks: split {p.split} holds no golden task")
    elif tasks and p.experiment not in NO_MDE_EXPERIMENTS:
        out += mde_refusals(p, len(tasks))
    out += _arm_refusals(p)
    if cache:
        out.append("cache: --cache is refused (cached runs look live)")
    if p.impl != "winsim":
        out.append(f"not_winsim: impl {p.impl}; bench runs use WinSim only")
    if p.split in ("heldout", "all") and not p.final:
        out.append(f"heldout_not_final: split {p.split} needs a final experiment ({', '.join(sorted(FINAL_EXPERIMENTS))})")
    if p.final and p.split != "heldout":
        out.append(f"final_not_heldout: a {p.experiment} experiment runs on split heldout, not {p.split}")
    if (seeds := seed_refusal(p)) is not None:
        out.append(seeds)
    if (rerun := rerun_refusal(p, runs_root, resume=resume)) is not None:
        out.append(rerun)
    return out


def seed_refusal(p: Prereg) -> str | None:
    """Seed separation: every seed seed_base .. seed_base + k - 1 lies in its split's range (all: the dev range)."""
    lo, hi = SEED_RANGES["heldout" if p.split == "heldout" else "dev"]
    if lo <= p.seed_base and p.seed_base + p.k <= hi:
        return None
    return f"seed_range: seeds {p.seed_base}..{p.seed_base + p.k - 1} leave [{lo}, {hi}) of split {p.split}"


def rerun_refusal(p: Prereg, runs_root: Path, *, resume: bool = False) -> str | None:
    """A final whose FINAL.lock exists ran already; any prereg whose results dir holds anything else is not re-run
    into it (a re-run needs a new prereg id the owner signs). Under `resume` a final is refused (it never resumes)
    and a non-final's results dir may hold its first pass (M6b D5)."""
    if resume:
        return "resume_final: a final never resumes (its harness errors stay recorded for its gate)" if p.final else None
    results = results_dir(p, runs_root)
    if p.final and (results / LOCK).exists():
        return f"already_run: {LOCK} exists; a final runs once (a re-run needs a new prereg id)"
    if results.is_dir() and any(results.iterdir()):
        return "results_exist: this prereg's results dir is not empty (a re-run needs a new prereg id)"
    return None
