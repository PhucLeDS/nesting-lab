"""The three kinds of job. Each module has one `run(job)` that fills job.plans (and trace, log, preview)."""

from . import marker, plan, renest, table_curve

RUNNERS = {"plan": plan.run, "marker": marker.run, "renest": renest.run, "table_curve": table_curve.run}
