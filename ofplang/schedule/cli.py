"""Command-line interface for ofplang.schedule.

Thin presentation layer over the library. Subcommands:

    ofp-schedule validate [--kind ...] [--format ...] <file>...
    ofp-schedule schedule <workflow> --env <env> [--document <doc>] [-o <file>] [--format yaml|json]
    ofp-schedule visualize <plan> [--view device|workflow|lane] [-o <file>]

`validate` runs the schema validators (SPECIFICATIONS.md §9); `schedule` produces
an execution plan (§6) from a v0 workflow and an execution environment, and with
`--document` (an execution document that sets `now`) replans from a prior status
(§7); `visualize` renders a plan as a self-contained HTML/SVG Gantt chart. All
logic lives in the library so the CLI cannot drift from it.

`schedule` first runs the workflow through `ofplang-validate` as a one-shot front
door (extension-tolerant) so a malformed workflow fails with clear diagnostics
rather than being silently mis-scheduled. The front door also resolves `$import`
(spec §3) and hands the scheduler the expanded document, so what was validated is
exactly what is scheduled. Pass `--no-validate` to skip the front door (e.g. when
already validated upstream); `$import` is still expanded, as that is structural,
not a validation check.

`--no-validate` does not turn validation off. The reader asks validate again and
keeps the findings it answers with (`scheduler/guards.py::REFUSED`, D72), so a
workflow failing one of those is still refused, with the same code -- by the
library rather than by this front door.

Exit codes:
    0  success (valid, or a plan was produced)
    1  validation errors, or no feasible schedule
    2  usage / input error
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from pathlib import Path

import yaml
from ofplang.validate import EXTENSION_TOLERANT, expand
from ofplang.validate import validate as validate_workflow
from ofplang.validate.yamlnode import YamlError

from ofplang.schedule import PLANNERS, JobInput
from ofplang.schedule import schedule as run_schedule
from ofplang.schedule import schedule_jobs as run_schedule_jobs
from ofplang.schedule.core import yamlnode
from ofplang.schedule.core.diagnostics import ERROR, ValidationResult
from ofplang.schedule.core.yamlnode import YMap, YNode
from ofplang.schedule.scheduler.plan import to_yaml
from ofplang.schedule.scheduler.visualize import render_html, render_svg
from ofplang.schedule.validation.document import validate_document_node
from ofplang.schedule.validation.environment import validate_environment_node

EXIT_OK = 0
EXIT_INVALID = 1
EXIT_USAGE = 2

_RED = "\033[31m"
_YELLOW = "\033[33m"
_GREEN = "\033[32m"
_DIM = "\033[2m"
_RESET = "\033[0m"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ofp-schedule", description="Schedule ofplang v0 documents."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    v = sub.add_parser("validate", help="validate an environment definition or execution document")
    v.add_argument("paths", nargs="+", metavar="FILE")
    v.add_argument(
        "--kind",
        choices=["auto", "environment", "document"],
        default="auto",
        help="which schema to validate against (default: auto-detect)",
    )
    v.add_argument("--format", choices=["text", "json"], default="text", help="output format")
    v.add_argument("-q", "--quiet", action="store_true", help="show only the summary")
    v.add_argument("--no-color", action="store_true", help="disable ANSI color")

    s = sub.add_parser("schedule", help="produce an execution plan from a workflow and environment")
    s.add_argument(
        "workflow",
        metavar="WORKFLOW",
        nargs="+",
        help="ofplang v0 workflow YAML. Give several to plan them together against "
        "one environment (SPEC §6.11): they compete for the same machines and draw "
        "on the same consumable stocks, so a refill neither needs alone is planned "
        "once for both. Each is numbered job1, job2, ... in the order written, and "
        "every activity in the plan carries the job it belongs to; write ID=FILE to "
        "name a job yourself (the same file may be given more than once)",
    )
    s.add_argument(
        "--env", required=True, metavar="ENV", help="execution environment definition YAML"
    )
    s.add_argument(
        "--document",
        metavar="DOC",
        help="execution document (§6): carries the interface boundary constraint (§6.8), and — "
        "when it sets `now` — the prior status to replan from "
        "(fix completed/running, re-optimise the rest)",
    )
    s.add_argument(
        "--running-margin",
        type=int,
        default=0,
        metavar="N",
        help="safety margin: a running activity's fixed end is clamped up to now + N (default: 0)",
    )
    s.add_argument(
        "--withdraw",
        action="append",
        default=[],
        metavar="ID",
        help="a job leaving the plan (repeatable): its roster entry and its history "
        "go, and what it was holding is written down before they do -- everything "
        "except the final outputs you bound, which leaving says you collected. Give "
        "no workflow for it: there is nothing left to plan. Refused while the "
        "document says work is still to be done or running, and refused if the job "
        "drew on a stock since the moment `inventories` states its levels for "
        "(pass --carry-levels-to-now as well, or its draws would be given back)",
    )
    s.add_argument(
        "--carry-levels-to-now",
        action="store_true",
        help="restate `inventories` as of `now` instead of echoing the moment it was "
        "given. The scheduler never moves that moment by itself: working out the "
        "levels is the half it can do and you cannot, and deciding whether the "
        "history before the moment may be let go of is the half only you can",
    )
    s.add_argument(
        "--ignore-resources",
        action="store_true",
        help="switch off consumable resources: the environment's declarations are "
        "still checked for shape but nothing is applied, and the plan is shaped as "
        "it would be from an environment that never declared one (a relaxation, so "
        "it never turns a solvable instance unsolvable)",
    )
    s.add_argument(
        "--max-transport-legs",
        type=int,
        default=1,
        metavar="N",
        help="how many transport activities one Object-bearing arc may be moved in "
        "(SPEC §4.5); default 1, a single hop per arc. Above 1, an arc whose "
        "endpoints are further apart is moved through relays (§6.4.1) -- a device "
        "reachable at one position only, a plate crossing a hand-off station. Only "
        "routes of the fewest possible moves are offered, so raising it never sends "
        "a move that could be direct round by way of somewhere else; it only makes "
        "reachable what was refused as arc_unreachable",
    )
    s.add_argument(
        "--planner",
        choices=PLANNERS,
        default="cpsat",
        help="how to produce the schedule. `cpsat` searches for one and can prove it "
        "optimal; `greedy` builds one in milliseconds and proves nothing about it, "
        "which is what to ask for when an answer is wanted sooner than an optimum. A "
        "plan that was built rather than searched for says so (`plan_constructed`), "
        "and a shape the builder does not handle is reported as `planner_unsupported` "
        "-- which says nothing about whether the plan can be scheduled; default: cpsat",
    )
    s.add_argument(
        "--max-time",
        type=float,
        default=None,
        metavar="SECONDS",
        help="give up searching after SECONDS and return the best schedule found so "
        "far (which may be unproven, or nothing at all); default: search until the "
        "optimum is proven",
    )
    s.add_argument(
        "--seed",
        type=int,
        default=None,
        metavar="N",
        help="reproducible solve: fix the CP-SAT seed to N and use a single worker "
        "(default: non-deterministic multi-worker search)",
    )
    s.add_argument("-o", "--out", metavar="FILE", help="write the plan here (default: stdout)")
    s.add_argument("--format", choices=["yaml", "json"], default="yaml", help="plan output format")
    s.add_argument(
        "--no-validate",
        action="store_true",
        help="skip the one-shot ofplang-validate front-door check of the workflow "
        "(use when it was already validated upstream, e.g. by the `ofp` umbrella CLI)",
    )

    z = sub.add_parser("visualize", help="render an execution plan as an HTML/SVG Gantt chart")
    z.add_argument("plan", metavar="PLAN", help="execution plan/document YAML")
    z.add_argument(
        "--view", choices=["device", "workflow", "lane"], default="device", help="lane layout"
    )
    z.add_argument(
        "--theme",
        choices=["light", "dark", "auto"],
        default="light",
        help="light/dark = fixed colours (PowerPoint-safe); auto = adapts to the viewer "
        "(browsers only)",
    )
    z.add_argument(
        "--format",
        choices=["html", "svg"],
        default=None,
        help="output format (default: svg, or html when -o ends in .html)",
    )
    z.add_argument("-o", "--out", metavar="FILE", help="write the chart here (default: stdout)")

    return parser


def _detect_kind(root: YNode | None) -> str | None:
    """Guess the document kind from the top-level keys of an already-parsed
    document; None if ambiguous (including a document that is not a mapping, or
    absent because it did not parse)."""
    if not isinstance(root, YMap):
        return None
    if "activities" in root:
        return "document"
    if "devices" in root or "processes" in root:
        return "environment"
    return None


def _validate_one(root: YNode | None, kind: str) -> ValidationResult:
    return (
        validate_environment_node(root)
        if kind == "environment"
        else validate_document_node(root)
    )


def _color_enabled(no_color: bool) -> bool:
    return not no_color and sys.stdout.isatty()


def _render_text(results: list[tuple[str, ValidationResult]], quiet: bool, color: bool) -> str:
    def c(text: str, code: str) -> str:
        return f"{code}{text}{_RESET}" if color else text

    lines: list[str] = []
    total_errors = 0
    total_warnings = 0
    multi = len(results) > 1

    for path, result in results:
        for diag in result.diagnostics:
            if diag.severity == ERROR:
                total_errors += 1
            else:
                total_warnings += 1
        if result.ok and not result.diagnostics:
            if not quiet and multi:
                lines.append(f"{path}: {c('OK', _GREEN)}")
            continue
        if not quiet:
            for diag in result.diagnostics:
                locator = diag.location or (diag.path or "<root>")
                tag = c("error", _RED) if diag.severity == ERROR else c("warning", _YELLOW)
                detail = f"  {c(diag.path, _DIM)}" if diag.location and diag.path else ""
                message = f"  {diag.message}" if diag.message else ""
                lines.append(f"{locator}: {tag} {diag.code}{detail}{message}")

    if total_errors == 0:
        summary = f"all valid ({len(results)} file{'s' if len(results) != 1 else ''})"
        if total_warnings:
            summary += f", {total_warnings} warning{'s' if total_warnings != 1 else ''}"
        lines.append(c(summary, _GREEN))
    else:
        lines.append(c(f"{total_errors} error{'s' if total_errors != 1 else ''}", _RED))
    return "\n".join(lines)


def _render_json(results: list[tuple[str, ValidationResult]]) -> str:
    payload = {
        "ok": all(r.ok for _, r in results),
        "results": [
            {
                "file": path,
                "ok": result.ok,
                "diagnostics": [
                    {
                        "code": d.code,
                        "severity": d.severity,
                        "path": d.path,
                        "message": d.message,
                        "file": d.file,
                        "line": d.line,
                        "col": d.col,
                    }
                    for d in result.diagnostics
                ],
            }
            for path, result in results
        ],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


def _cmd_validate(args) -> int:
    missing = [p for p in args.paths if not Path(p).is_file()]
    if missing:
        for p in missing:
            print(f"ofp-schedule: cannot open {p!r}: no such file", file=sys.stderr)
        return EXIT_USAGE

    results: list[tuple[str, ValidationResult]] = []
    for path in args.paths:
        kind = args.kind
        # Parsed once per file: the same tree tells us the kind and is what the
        # validator checks (it used to be read once for each).
        try:
            root: YNode | None = yamlnode.load_source(path)
        except yaml.YAMLError as exc:
            # A file that does not parse as YAML is an input error, not a schema
            # validation result. With an explicit --kind, name the parse error
            # (mirrors _cmd_visualize); under auto-detect there is nothing to detect
            # from, so it falls through to the report below, as it did before.
            if kind != "auto":
                print(f"ofp-schedule: cannot parse {path!r}: {exc}", file=sys.stderr)
                return EXIT_USAGE
            root = None
        if kind == "auto":
            kind = _detect_kind(root)
            if kind is None:
                print(
                    f"ofp-schedule: cannot determine kind of {path!r}; pass --kind",
                    file=sys.stderr,
                )
                return EXIT_USAGE
        results.append((path, _validate_one(root, kind)))

    if args.format == "json":
        print(_render_json(results))
    else:
        print(_render_text(results, args.quiet, _color_enabled(args.no_color)))

    return EXIT_OK if all(r.ok for _, r in results) else EXIT_INVALID


def _front_door_validate(workflow_path: str) -> dict | None:
    """Validate a workflow as portable v0 before scheduling (spec §2/§3, etc.) and
    return its import-expanded document.

    The library refuses only what its own reading would otherwise lose (D72), so
    this CLI front door runs the full ofplang-validate pass once: every other way
    a workflow can fail v0 is reported here, and reported before scheduling starts
    rather than part-way through reading. Returns the expanded
    document (plain dict) when the workflow is valid, so exactly what was
    validated is what gets scheduled (`$import` is resolved here, not re-read
    unexpanded by the library); otherwise prints each error and returns None.
    Uses extension-tolerant mode so `x-` extension keys — which the scheduler
    itself tolerates — are not rejected at the door.
    """
    result = validate_workflow(workflow_path, mode=EXTENSION_TOLERANT, expand=True)
    if result.ok:
        return result.document
    for diag in result.diagnostics:
        if diag.file and diag.line:
            locator = f"{diag.file}:{diag.line}:{diag.col}"
        else:
            locator = diag.path or "<root>"
        detail = f"  {diag.path}" if diag.file and diag.path else ""
        message = f"  {diag.message}" if diag.message else ""
        print(f"{locator}: error {diag.code}{detail}{message}", file=sys.stderr)
    return None


def _parse_job_args(specs: list[str]) -> list[tuple[str, str]] | None:
    """Read the positional WORKFLOW arguments as (job id, path) pairs.

    A bare path is numbered by position -- `job1`, `job2`, ... -- which is what makes
    giving the *same* workflow twice work, the common way to ask for two runs of one
    protocol. `ID=FILE` names a job instead, for a plan whose activities should read
    by what the job is rather than by when it was written. Ids must be unique; a
    path that itself contains `=` can still be given by naming it.
    """
    jobs: list[tuple[str, str]] = []
    for position, spec in enumerate(specs, start=1):
        name, sep, path = spec.partition("=")
        if sep and name and not Path(spec).is_file():
            jobs.append((name, path))
        else:
            jobs.append((f"job{position}", spec))
    seen = [job_id for job_id, _ in jobs]
    duplicate = next((i for i in seen if seen.count(i) > 1), None)
    if duplicate is not None:
        print(f"ofp-schedule: job id {duplicate!r} is used more than once", file=sys.stderr)
        return None
    return jobs


def _cmd_schedule(args) -> int:
    doc = args.document
    specs = _parse_job_args(args.workflow)
    if specs is None:
        return EXIT_USAGE
    inputs = [path for _, path in specs] + [args.env] + ([doc] if doc else [])
    for p in inputs:
        if not Path(p).is_file():
            print(f"ofp-schedule: cannot open {p!r}: no such file", file=sys.stderr)
            return EXIT_USAGE

    # Front door: validate each workflow as portable v0 once, unless suppressed,
    # and resolve `$import` so the scheduler runs exactly the document that was
    # validated (not a re-read, unexpanded file). A validation failure is an
    # invalid document (EXIT_INVALID), mirroring the `validate` subcommand; the
    # scheduler library is not invoked in that case. `$import` expansion is a
    # structural step independent of validation, so it still runs under
    # `--no-validate`; a structural failure there is an input error (EXIT_USAGE).
    #
    # The same file given twice is validated and expanded twice. It is cheap next to
    # the solve, and the alternative -- handing both jobs one expanded document --
    # would have them share a mutable structure for no gain.
    workflows: list[dict] = []
    for _, path in specs:
        if args.no_validate:
            try:
                workflows.append(expand(path))
            except YamlError as exc:
                print(f"ofp-schedule: cannot expand {path!r}: {exc}", file=sys.stderr)
                return EXIT_USAGE
        else:
            validated = _front_door_validate(path)
            if validated is None:
                return EXIT_INVALID
            workflows.append(validated)

    # A move takes at least one transport activity, so a cap below that says no arc
    # may be served at all -- which would report every one of them unreachable and
    # read as a defect rather than as what was asked for.
    if args.max_transport_legs < 1:
        print(
            f"ofp-schedule: --max-transport-legs must be at least 1, "
            f"got {args.max_transport_legs}",
            file=sys.stderr,
        )
        return EXIT_USAGE

    try:
        # One workflow keeps the single-job entry point, so its plan is exactly what
        # it has always been -- no `job` on any activity (SPEC §6.11).
        #
        # 🔴 Unless a job is being withdrawn. Withdrawing is the one way a joint plan
        # shrinks, and it shrinks to one job more often than to any other number --
        # so the last one standing has to stay a *job*, keeping its roster entry and
        # its name, rather than becoming the unnamed single workflow whose plan says
        # nothing about which job it is.
        if len(specs) == 1 and not args.withdraw:
            report = run_schedule(
                workflows[0],
                args.env,
                document_path=doc,
                running_task_margin=args.running_margin,
                max_time_seconds=args.max_time,
                random_seed=args.seed,
                ignore_resources=args.ignore_resources,
                max_transport_legs=args.max_transport_legs,
                planner=args.planner,
                workflow_source=specs[0][1],
            )
        else:
            report = run_schedule_jobs(
                [
                    JobInput(job_id, workflow, path)
                    for (job_id, path), workflow in zip(specs, workflows, strict=True)
                ],
                args.env,
                document_path=doc,
                running_task_margin=args.running_margin,
                max_time_seconds=args.max_time,
                random_seed=args.seed,
                ignore_resources=args.ignore_resources,
                max_transport_legs=args.max_transport_legs,
                planner=args.planner,
                withdraw=args.withdraw,
                carry_levels_to_now=args.carry_levels_to_now,
            )
    except yaml.YAMLError as exc:
        # Malformed workflow / environment / document YAML is an input error.
        print(f"ofp-schedule: cannot parse input: {exc}", file=sys.stderr)
        return EXIT_USAGE
    # Warnings go out whether or not a plan came of it. They say a feature was
    # accepted and then not applied -- `resources_ignored` -- which changes what
    # the plan means, and a *successful*
    # schedule is precisely the case where nothing else would ever mention it.
    for diag in report.diagnostics:
        if diag.severity == ERROR:
            continue
        locator = diag.location or diag.path or "<input>"
        message = f"  {diag.message}" if diag.message else ""
        print(f"{locator}: warning {diag.code}{message}", file=sys.stderr)

    if not report.ok:
        # Surface every error diagnostic (missing location falls back to a path).
        for diag in report.diagnostics:
            if diag.severity != ERROR:
                continue
            locator = diag.location or diag.path or "<input>"
            message = f"  {diag.message}" if diag.message else ""
            print(f"{locator}: error {diag.code}{message}", file=sys.stderr)
        return EXIT_INVALID

    assert report.plan is not None  # report.ok (checked above) implies a plan
    text = (
        to_yaml(report.plan)
        if args.format == "yaml"
        else json.dumps(report.plan, indent=2, ensure_ascii=False)
    )
    if args.out:
        Path(args.out).write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
        print(
            f"ofp-schedule: wrote plan to {args.out} "
            f"(outcome={report.outcome}, makespan={report.makespan})",
            file=sys.stderr,
        )
    else:
        print(text if not text.endswith("\n") else text, end="" if text.endswith("\n") else "\n")
    return EXIT_OK


def _cmd_visualize(args) -> int:
    if not Path(args.plan).is_file():
        print(f"ofp-schedule: cannot open {args.plan!r}: no such file", file=sys.stderr)
        return EXIT_USAGE
    try:
        plan = yaml.safe_load(Path(args.plan).read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        print(f"ofp-schedule: cannot parse {args.plan!r}: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if not isinstance(plan, dict) or "activities" not in plan:
        print(
            f"ofp-schedule: {args.plan!r} is not an execution document (no 'activities')",
            file=sys.stderr,
        )
        return EXIT_USAGE

    # Format: explicit --format wins; otherwise the default is svg, except when
    # the -o path clearly asks for html (.html / .htm).
    fmt = args.format
    if fmt is None:
        fmt = "html" if (args.out and args.out.lower().endswith((".html", ".htm"))) else "svg"

    render = render_svg if fmt == "svg" else render_html
    text = render(plan, view=args.view, theme=args.theme)
    if args.out:
        Path(args.out).write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
        print(
            f"ofp-schedule: wrote {args.view} view ({fmt}, {args.theme}) to {args.out}",
            file=sys.stderr,
        )
    else:
        print(text, end="" if text.endswith("\n") else "\n")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    # Emit UTF-8 to stdout regardless of the console's default encoding (e.g. a
    # cp932 Windows console), so piped SVG/YAML never hits an encode error.
    # AttributeError/ValueError when stdout is not a real TextIO (e.g. under capture).
    with contextlib.suppress(AttributeError, ValueError):
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

    args = _build_parser().parse_args(argv)
    if args.command == "validate":
        return _cmd_validate(args)
    if args.command == "schedule":
        return _cmd_schedule(args)
    if args.command == "visualize":
        return _cmd_visualize(args)
    return EXIT_USAGE  # pragma: no cover - argparse enforces a subcommand


if __name__ == "__main__":  # pragma: no cover - module entry
    raise SystemExit(main())
