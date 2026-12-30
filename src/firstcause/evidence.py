"""Turn raw data into short facts, each with a number that a conclusion has to point to."""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from statistics import median

from .source import Alert, Live, Snapshot, when

KINDS = {"logs": "L", "spans": "T", "metrics": "M", "changes": "C"}
_VARIABLE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f-]{27}\b|\b0x[0-9a-f]+\b|\b[0-9a-f]{12,}\b|\d+(?:\.\d+)?")
_SECRETS = re.compile(
    r"(?P<keep>(?:password|passwd|secret|token|api[-_]?key|authorization)[\"']?\s*[:=]\s*(?:bearer\s+)?)[^\s,;\"']+"
    r"|\b(?:sk|ghp|gho|xox[bap])[-_][\w-]{10,}|\bAKIA[0-9A-Z]{16}\b|\beyJ[\w-]+\.[\w-]+\.[\w-]+"
    r"|(?<=://)[^/\s:@]+:[^/\s@]+(?=@)",
    re.IGNORECASE,
)
_BAD = ("error", "fatal", "critical")
_MOST = 12  # facts per answer, so one noisy service cannot fill the model's memory


def mask(text: str) -> str:
    return _SECRETS.sub(lambda m: f"{m['keep'] or ''}***", text)


@dataclass(frozen=True)
class Fact:
    id: str
    kind: str
    service: str
    time: datetime | None  # when it started
    text: str
    points: tuple[tuple[datetime, float], ...] = ()
    unusual: bool = False  # clearly different from the start of the window
    label: str = ""  # a few words for the picture

    def line(self) -> str:
        at = f"{self.time:%H:%M} " if self.time else ""
        return f"[{self.id}] {at}{self.service}: {self.text}"


@dataclass
class Notebook:
    """Every fact that was looked up. A conclusion may only point to facts that are in here."""

    source: Snapshot | Live
    alert: Alert
    facts: dict[str, Fact] = field(default_factory=dict)
    _known: dict[tuple, str] = field(default_factory=dict)
    _count: dict[str, int] = field(default_factory=lambda: defaultdict(int))

    def look(self, kind: str, service: str, contains: str = "") -> list[Fact]:
        rows = self.source.get(kind, service)
        read = {"logs": self._logs, "spans": self._spans, "metrics": self._metrics, "changes": self._changes}
        found = read[kind](rows)
        if contains:
            found = [f for f in found if contains.lower() in f["text"].lower()]
        return [self._keep(kind, service, f) for f in found[:_MOST]]

    def _keep(self, kind: str, service: str, new: dict) -> Fact:
        text = mask(new.pop("text"))
        key = (kind, service, text)
        if key not in self._known:
            self._count[kind] += 1
            self._known[key] = name = f"{KINDS[kind]}{self._count[kind]}"
            self.facts[name] = Fact(name, kind, service, text=text, **new)
        return self.facts[self._known[key]]

    def _logs(self, rows: list[dict]) -> list[dict]:
        """One fact per kind of message. New and bad ones come first."""
        groups: dict[tuple, list[dict]] = defaultdict(list)
        for row in rows:
            groups[row["level"].lower(), _VARIABLE.sub("#", row["message"])].append(row)
        out = []
        for (level, _), same in groups.items():
            first, last = when(same[0]["time"]), when(same[-1]["time"])
            new = first > self._calm_until(rows)
            often = "once" if len(same) == 1 else f"{len(same)} times until {last:%H:%M}"
            note = ", not seen before" if new else ""
            text = f"{level} log, {often}{note}: {same[-1]['message'][:400]}"
            out.append({"time": first, "text": text, "unusual": new and level in _BAD, "label": same[-1]["message"]})
        return sorted(out, key=lambda f: (not f["unusual"], "info log" in f["text"], f["time"]))

    def _calm_until(self, rows: list[dict]) -> datetime:
        times = [when(r["time"]) for r in rows]
        return min(times) + (max(times) - min(times)) / 3

    def _spans(self, rows: list[dict]) -> list[dict]:
        """Compare each operation at the start of the window with the time just before the alert."""
        out = []
        by_operation: dict[str, list[dict]] = defaultdict(list)
        for row in rows:
            by_operation[row["operation"]].append(row)
        for operation, same in by_operation.items():
            same.sort(key=lambda r: when(r["time"]))
            third = max(1, len(same) // 3)
            before, after = same[:third], same[-third // 2 :]
            failed = [round(100 * sum(not r["ok"] for r in part) / len(part)) for part in (before, after)]
            slow = [sorted(r["ms"] for r in part)[int(0.95 * (len(part) - 1))] for part in (before, after)]
            broken, slower = failed[1] >= failed[0] + 10, slow[1] > 2 * slow[0]
            bad = [(broken and not r["ok"]) or (slower and r["ms"] > 2 * slow[0]) for r in same]
            start = self._lasting(bad, same)
            text = f"{operation}: {failed[0]}% failed before, {failed[1]}% now. "
            text += f"95% finished in {slow[0]} ms, now {slow[1]} ms"
            label = f"{operation} fails" if broken else f"{operation} is slow"
            out.append({"time": start, "text": text, "unusual": broken or slower, "label": label})
        return out

    @staticmethod
    def _lasting(bad: list[bool], rows: list[dict]) -> datetime | None:
        """When the trouble began to stay. A single failure hours earlier is not the start."""
        usual = sum(bad[-10:]) / 2
        return next((when(r["time"]) for i, r in enumerate(rows) if bad[i] and sum(bad[i : i + 10]) >= usual), None)

    def _metrics(self, rows: list[dict]) -> list[dict]:
        out = []
        for row in rows:
            points = tuple((when(t), float(v)) for t, v in row["points"])
            if len(points) < 3:
                continue
            calm = [v for _, v in points[: max(3, len(points) // 3)]]
            usual = median(calm)
            room = max(4 * median(abs(v - usual) for v in calm), 0.3 * abs(usual), 1e-9)
            start = next((t for t, v in points if abs(v - usual) > room), None)
            furthest = max((v for _, v in points), key=lambda v: abs(v - usual))
            unit = f" {row['unit']}" if row.get("unit") else ""
            text = f"{row['name']}: usually {usual:g}{unit}, "
            text += f"reached {furthest:g}{unit}, now {points[-1][1]:g}{unit}" if start else "no real change"
            out.append({"time": start, "text": text, "points": points, "unusual": bool(start), "label": row["name"]})
        return sorted(out, key=lambda f: not f["unusual"])

    def _changes(self, rows: list[dict]) -> list[dict]:
        rows = [r for r in rows if when(r["time"]) <= self.alert.time]
        rows.sort(key=lambda r: when(r["time"]), reverse=True)
        out = []
        for row in rows:
            minutes = round((self.alert.time - when(row["time"])).total_seconds() / 60)
            detail = f" ({row['detail']})" if row.get("detail") else ""
            text = f"{row['kind']}, {minutes} minutes before the alert: {row['title']}{detail}"
            out.append({"time": when(row["time"]), "text": text, "label": row["title"], "unusual": False})
        return out
