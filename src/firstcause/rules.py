"""The baseline: what a few fixed rules can find without any AI."""

import re
from collections.abc import Callable
from datetime import timedelta

from .evidence import Fact, Notebook

_MESSAGES = (
    ("expired_certificate", r"certificate (?:has )?expired", "An expired certificate stops", "Renew the certificate."),
    ("disk_full", r"no space left|disk (?:is )?full", "No disk space left on", "Free up or add disk space."),
    (
        "resource_exhaustion",
        r"out of memory|oomkilled",
        "Not enough memory for",
        "Restart the service, then raise its memory limit.",
    ),
    (
        "dependency_outage",
        r"\b50[234]\b.*unavailable|provider .*down",
        "An outside system is down for",
        "Switch to a fallback until it is back.",
    ),
)
_CHANGES = {
    "deploy": ("bad_deploy", "Roll back this version."),
    "config": ("config_change", "Restore the old setting."),
    "flag": ("feature_flag", "Switch the flag off."),
    "migration": ("schema_change", "Undo the migration."),
}
_RECENT = timedelta(minutes=15)


def investigate(book: Notebook, step: Callable[[str], None]) -> dict:
    services = book.source.services
    traces = {name: [f for f in book.look("spans", name) if f.unusual] for name in services}
    step(f"Compared the traces of {len(services)} services")
    sick = [name for name, facts in traces.items() if facts]
    # The deepest sick service: it has trouble, but nothing it calls does.
    service = next((s for s in sick if not any(c in sick for c in services[s])), book.alert.service)
    step(f"Followed the failure down to {service}")
    metrics = [f for f in book.look("metrics", service) if f.unusual]
    signs = traces.get(service, []) + metrics
    logs = [f for f in book.look("logs", service) if f.unusual]
    changes = book.look("changes", service)
    step(f"Looked at the logs, metrics and changes of {service}")

    def answer(cause: str, proof: list[Fact], headline: str, fix: str) -> dict:
        return {
            "cause": cause,
            "service": service,
            "headline": headline,
            "explanation": f"{headline}. A fixed rule matched, so check the evidence before you act.",
            "evidence": [f.id for f in proof],
            "confidence": "medium",
            "fix": fix,
        }

    for cause, pattern, headline, fix in _MESSAGES:
        for log in logs:
            if re.search(pattern, log.text, re.IGNORECASE):
                return answer(cause, [log, *signs[:2]], f"{headline} {service}", fix)
    starts = [f.time for f in signs + logs if f.time]
    begin = min(starts, default=book.alert.time)
    for change in changes:
        kind = change.text.partition(",")[0]
        if kind in _CHANGES and change.time and timedelta(0) <= begin - change.time <= _RECENT:
            cause, fix = _CHANGES[kind]
            return answer(cause, [change, *logs[:1], *signs[:2]], f"{change.label} broke {service}", fix)
    for metric in metrics:
        if re.search(r"requests", metric.label, re.IGNORECASE):
            return answer("traffic_spike", [metric, *signs[:2]], f"{service} gets far more traffic", "Add capacity.")
    return {
        "cause": "unknown",
        "service": "unknown",
        "headline": "The cause is still unknown",
        "explanation": "No rule matched.",
        "fix": "",
        "evidence": [],
    }
