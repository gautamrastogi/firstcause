"""Where the facts come from: a folder with exported data, or your live systems."""

import json
import os
import subprocess
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path


class SourceError(ValueError):
    pass


def when(value: str | datetime) -> datetime:
    time = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    return time if time.tzinfo else time.replace(tzinfo=UTC)


@dataclass(frozen=True)
class Alert:
    title: str
    service: str
    time: datetime
    detail: str = ""

    @classmethod
    def read(cls, data: dict) -> "Alert":
        try:
            return cls(data["title"], data["service"], when(data["time"]), data.get("detail", ""))
        except (KeyError, TypeError, ValueError) as error:
            raise SourceError(f"The alert needs a title, a service and a time: {error}") from None


@dataclass
class Snapshot:
    """Everything recorded around one incident."""

    services: dict[str, list[str]]  # each service and the services it calls
    logs: list[dict] = field(default_factory=list)  # time, service, level, message
    spans: list[dict] = field(default_factory=list)  # time, service, operation, ms, ok
    metrics: list[dict] = field(default_factory=list)  # service, name, unit, points
    changes: list[dict] = field(default_factory=list)  # time, service, kind, title, detail

    def get(self, kind: str, service: str) -> list[dict]:
        return [x for x in getattr(self, kind) if x["service"] == service]


_LINES, _WHOLE = ("logs", "spans"), ("metrics", "changes")


def save(folder: Path, alert: Alert, data: Snapshot) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    whole = {
        "alert": {**vars(alert), "time": alert.time.isoformat()},
        "services": data.services,
        **{k: getattr(data, k) for k in _WHOLE},
    }
    for name, value in whole.items():
        (folder / f"{name}.json").write_text(json.dumps(value, indent=1) + "\n", encoding="utf-8")
    for name in _LINES:
        text = "".join(json.dumps(x) + "\n" for x in getattr(data, name))
        (folder / f"{name}.jsonl").write_text(text, encoding="utf-8")


def load(folder: Path) -> tuple[Alert, Snapshot]:
    def read(name: str, default: object) -> object:
        path = folder / name
        if not path.exists():
            return default
        text = path.read_text(encoding="utf-8")
        try:
            return [json.loads(x) for x in text.splitlines() if x.strip()] if name.endswith("l") else json.loads(text)
        except json.JSONDecodeError as error:
            raise SourceError(f"{path}: {error}") from None

    if not (folder / "alert.json").exists():
        raise SourceError(f"{folder} has no alert.json")
    alert = Alert.read(read("alert.json", {}))
    data = Snapshot(
        services=read("services.json", {alert.service: []}),
        **{k: read(f"{k}.jsonl", []) for k in _LINES},
        **{k: read(f"{k}.json", []) for k in _WHOLE},
    )
    return alert, data


class Live:
    """Reads Prometheus, Loki and git. Nothing is ever written to them."""

    def __init__(self, config: Path, alert: Alert, minutes: int = 60):
        try:
            self.config = tomllib.loads(config.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as error:
            raise SourceError(f"{config}: {error}") from None
        self.services: dict[str, list[str]] = self.config.get("services", {alert.service: []})
        self.start, self.end = alert.time - timedelta(minutes=minutes), alert.time
        self._cache: dict[tuple[str, str], list[dict]] = {}

    def get(self, kind: str, service: str) -> list[dict]:
        if (kind, service) not in self._cache:
            read = {"logs": self._loki, "metrics": self._prometheus, "changes": self._git}.get(kind)
            self._cache[kind, service] = read(service) if read else []
        return self._cache[kind, service]

    def _fetch(self, section: str, path: str, query: str, **extra: str) -> list[dict]:
        settings = self.config[section]
        values = {"query": query, "start": self.start.timestamp(), "end": self.end.timestamp(), **extra}
        url = f"{settings['url'].rstrip('/')}{path}?{urllib.parse.urlencode(values)}"
        if not url.startswith(("https://", "http://")):
            raise SourceError(f"{section}: the url must start with https:// or http://")
        request = urllib.request.Request(url)
        if name := settings.get("token_env"):
            if name not in os.environ:
                raise SourceError(f"Set {name} to read {section}")
            request.add_header("Authorization", f"Bearer {os.environ[name]}")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)["data"]["result"]
        except (urllib.error.URLError, KeyError, ValueError) as error:
            raise SourceError(f"Could not read {section}: {error}") from None

    def _prometheus(self, service: str) -> list[dict]:
        out = []
        for name, query in self.config.get("prometheus", {}).get("queries", {}).items():
            for series in self._fetch(
                "prometheus", "/api/v1/query_range", query.replace("$service", service), step="60"
            ):
                points = [[datetime.fromtimestamp(float(t), UTC).isoformat(), float(v)] for t, v in series["values"]]
                out.append({"service": service, "name": name, "unit": "", "points": points})
        return out

    def _loki(self, service: str) -> list[dict]:
        if "loki" not in self.config:
            return []
        query = self.config["loki"].get("query", '{service="$service"}').replace("$service", service)
        out = []
        for stream in self._fetch("loki", "/loki/api/v1/query_range", query, limit="5000", direction="backward"):
            for nanoseconds, message in stream["values"]:
                time = datetime.fromtimestamp(int(nanoseconds) / 1e9, UTC).isoformat()
                level = stream["stream"].get("level", "error" if "error" in message.lower() else "info")
                out.append({"time": time, "service": service, "level": level, "message": message})
        return sorted(out, key=lambda x: x["time"])

    def _git(self, service: str) -> list[dict]:
        """Commits on the branch you deploy from. A day back, because a change can take hours to bite."""
        folder = self.config.get("git", {}).get(service)
        if not folder:
            return []
        since, until = (self.end - timedelta(days=1)).isoformat(), self.end.isoformat()
        command = ["git", "-C", folder, "log", f"--since={since}", f"--until={until}", "--format=%cI%x1f%h%x1f%s"]
        result = subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)
        if result.returncode:
            raise SourceError(f"Could not read the changes of {service}: {result.stderr.strip()}")
        rows = [line.split("\x1f") for line in result.stdout.splitlines()]
        return [{"time": t, "service": service, "kind": "commit", "title": s, "detail": h} for t, h, s in rows]
