"""Writes the cron Lambda's EventBridge schedules into infra/sam/template.yaml from BEAT_JOBS.

    python -m scripts.gen_sam_schedules           # rewrite the generated block
    python -m scripts.gen_sam_schedules --check   # exit 1 if the template is out of date

Beat's schedule (app/workers/celery_app.py) is the one source of truth. The old hand-kept
list drifted to 5 of 11 jobs (audit M11); tests/test_sam_schedules.py fails on any drift.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

TEMPLATE = pathlib.Path(__file__).resolve().parents[1] / "infra" / "sam" / "template.yaml"
BEGIN = "        # BEGIN GENERATED SCHEDULES (scripts/gen_sam_schedules.py; do not edit by hand)"
END = "        # END GENERATED SCHEDULES"


def expression(schedule) -> str:
    """A Celery crontab as an EventBridge Scheduler expression (UTC)."""
    minute, hour = str(schedule._orig_minute), str(schedule._orig_hour)
    dom, month, dow = str(schedule._orig_day_of_month), str(schedule._orig_month_of_year), str(schedule._orig_day_of_week)
    if (dom, month, dow) != ("*", "*", "*"):
        raise ValueError(f"unsupported crontab {schedule!r}: only minute/hour fields are converted")
    if hour == "*" and minute.startswith("*/"):
        n = int(minute[2:])
        return f"rate({n} minute{'s' if n != 1 else ''})"
    if hour == "*":
        raise ValueError(f"unsupported crontab {schedule!r}")
    # EventBridge: cron(minutes hours day-of-month month day-of-week year); one of the
    # two day fields must be "?".
    return f"cron({minute} {hour} * * ? *)"


def block() -> str:
    from app.workers.celery_app import BEAT_JOBS

    lines = [BEGIN]
    for name, entry in sorted(BEAT_JOBS.items()):
        expr = expression(entry["schedule"])
        lines += [
            f"        {''.join(p.capitalize() for p in name.split('-'))}:",
            "          Type: ScheduleV2",
            "          Properties:",
            f"            ScheduleExpression: {expr}",
        ]
        if expr.startswith("cron("):
            lines.append("            ScheduleExpressionTimezone: UTC")
        lines.append(f"            Input: '{json.dumps({'job': name})}'")
    lines.append(END)
    return "\n".join(lines)


def current() -> str:
    text = TEMPLATE.read_text()
    start, end = text.index(BEGIN), text.index(END) + len(END)
    return text[start:end]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    fresh = block()
    if args.check:
        if current() != fresh:
            print("infra/sam/template.yaml schedules differ from BEAT_JOBS; run python -m scripts.gen_sam_schedules")
            return 1
        print("schedules match BEAT_JOBS")
        return 0
    text = TEMPLATE.read_text()
    TEMPLATE.write_text(text.replace(current(), fresh))
    print(f"wrote {fresh.count('Type: ScheduleV2')} schedules")
    return 0


if __name__ == "__main__":
    sys.exit(main())
