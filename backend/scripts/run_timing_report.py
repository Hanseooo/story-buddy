"""Run timing report (read-only, no network): per-stage time from exported checkpoints, and
per-call-kind time from a worker log's `provider_call` lines.

    python -m scripts.run_timing_report stages <checkpoints.csv> <jobs.csv>
    python -m scripts.run_timing_report calls <worker.log> [--jobs id1,id2]
"""

import argparse
import csv
import json
import re
import statistics
from collections import defaultdict
from datetime import datetime

HUMAN_STAGES = {"reveal", "moderation_review"}
_PREFIX = "branch:to:"


def _next_node(raw: str) -> str | None:
    """The node a checkpoint says runs next, from its updated_channels JSON."""
    try:
        channels = json.loads(raw) if raw.strip() else []
    except json.JSONDecodeError:
        return None
    for channel in channels or []:
        if isinstance(channel, str) and channel.startswith(_PREFIX):
            return channel[len(_PREFIX):]
    return None


def _stage_gaps(checkpoints_path: str) -> tuple[list[tuple[str, str, float]], int, list[datetime]]:
    """(thread, stage, seconds) per identified gap; total gaps; every timestamp."""
    threads: dict[str, list[tuple[datetime, str]]] = defaultdict(list)
    with open(checkpoints_path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            ts = datetime.fromisoformat(row["ts"])
            threads[row["thread_id"]].append((ts, row["updated_channels"]))
    gaps: list[tuple[str, str, float]] = []
    total = 0
    stamps: list[datetime] = []
    for thread, rows in threads.items():
        rows.sort(key=lambda r: r[0])
        stamps.extend(ts for ts, _ in rows)
        for (start, channels), (end, _) in zip(rows, rows[1:]):
            total += 1
            node = _next_node(channels)
            if node:
                gaps.append((thread, node, (end - start).total_seconds()))
    return gaps, total, stamps


def _table(title: str, seconds: dict[str, list[float]]) -> list[str]:
    lines = [title, "", "| stage | runs | median s | total s |", "|---|---|---|---|"]
    for stage, values in sorted(seconds.items()):
        lines.append(
            f"| {stage} | {len(values)} | {statistics.median(values):.1f} | {sum(values):.1f} |"
        )
    return lines + [""]


def stages(checkpoints_path: str, jobs_path: str) -> str:
    gaps, total, stamps = _stage_gaps(checkpoints_path)
    if not gaps or len(gaps) * 2 < total:
        return (
            f"inconclusive: {len(gaps)} of {total} checkpoint gaps name their stage "
            "(updated_channels is empty), so stage time cannot be read from this export."
        )
    with open(jobs_path, newline="", encoding="utf-8") as f:
        mode_of = {row["id"]: row["moderation_mode"] or "unknown" for row in csv.DictReader(f)}
    by_mode: dict[str, list[tuple[str, str, float]]] = defaultdict(list)
    for gap in gaps:
        by_mode[mode_of.get(gap[0], "unknown")].append(gap)

    out = []
    for mode, mode_gaps in sorted(by_mode.items()):
        machine: dict[str, list[float]] = defaultdict(list)
        human: dict[str, list[float]] = defaultdict(list)
        for _, stage, seconds in mode_gaps:
            (human if stage in HUMAN_STAGES else machine)[stage].append(seconds)
        out.append(f"## Moderation mode: {mode}\n")
        out.append(f"runs: {len({g[0] for g in mode_gaps})}\n")
        out += _table("Machine stages", machine)
        out += _table("Human wait (a person's time, not the pipeline's)", human)
    out.append(f"first checkpoint: {min(stamps).date()}  last checkpoint: {max(stamps).date()}")
    out.append(f"gaps identified: {len(gaps)} of {total}")
    return "\n".join(out)


_FIELD = re.compile(r"(\w+)=(\S*)")
DRAW_KINDS = {"image_draw", "image_edit"}


def calls(log_path: str, job_ids: set[str] | None = None) -> str:
    """Per-kind and per-job summary of `provider_call` log lines; other lines are ignored."""
    seconds: dict[str, list[float]] = defaultdict(list)
    failures: dict[str, int] = defaultdict(int)
    timeouts: dict[str, int] = defaultdict(int)
    jobs: dict[str, list[int]] = defaultdict(lambda: [0, 0])  # draws, failed calls
    with open(log_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            _, found, rest = line.partition("provider_call ")
            if not found:
                continue
            fields = dict(_FIELD.findall(rest))
            if job_ids is not None and fields.get("job_id") not in job_ids:
                continue
            kind, outcome = fields["kind"], fields["outcome"]
            seconds[kind].append(float(fields["seconds"]))
            failures[kind] += outcome == "failed"
            timeouts[kind] += outcome == "timed_out"
            job = jobs[fields.get("job_id", "")]
            job[0] += kind in DRAW_KINDS
            job[1] += outcome != "completed"
    out = ["| kind | calls | median s | total s | failures | time-outs |", "|---|---|---|---|---|---|"]
    for kind, values in sorted(seconds.items()):
        out.append(
            f"| {kind} | {len(values)} | {statistics.median(values):.1f} | {sum(values):.1f} "
            f"| {failures[kind]} | {timeouts[kind]} |"
        )
    out += ["", "| job | draws | failed calls |", "|---|---|---|"]
    out += [f"| {job or '(none)'} | {d} | {n} |" for job, (d, n) in sorted(jobs.items())]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="run_timing_report")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("stages", help="per-stage time from exported checkpoints")
    p.add_argument("checkpoints")
    p.add_argument("jobs")
    c = sub.add_parser("calls", help="per-kind time from a worker log")
    c.add_argument("log")
    c.add_argument("--jobs", help="comma-separated job ids to keep")
    args = parser.parse_args(argv)
    if args.command == "stages":
        print(stages(args.checkpoints, args.jobs))
    else:
        print(calls(args.log, set(args.jobs.split(",")) if args.jobs else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
