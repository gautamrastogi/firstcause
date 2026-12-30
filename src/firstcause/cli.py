"""Command line entry point."""

import argparse
import json
import sys
from pathlib import Path

from . import __doc__ as about
from . import bench, report
from .agent import Report, investigate
from .incidents import INCIDENTS, build, find
from .models import PROVIDERS, ModelError, connect
from .source import Alert, Live, SourceError, load, save

_NAMES = [i.name for i in INCIDENTS]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="firstcause", description=about)
    commands = parser.add_subparsers(dest="command", required=True)
    help_model = f"provider:model, such as ollama:qwen3. Providers: {', '.join(PROVIDERS)}. Default: rules, without AI"

    c = commands.add_parser("demo", help="investigate a built-in incident")
    c.add_argument("incident", nargs="?", default=_NAMES[0], choices=_NAMES)
    _output(c, help_model)
    c = commands.add_parser("investigate", help="investigate an alert of your own")
    c.add_argument("alert", type=Path, help="a folder with exported data, or a JSON file with the alert")
    c.add_argument("--config", type=Path, help="how to reach Prometheus, Loki and git (with a JSON alert)")
    c.add_argument("--minutes", type=int, default=60, help="how far to look back (default: 60)")
    _output(c, help_model)
    c = commands.add_parser("bench", help="score a model on the built-in incidents")
    c.add_argument("--model", default="rules", help=help_model)
    c = commands.add_parser("export", help="write a built-in incident to a folder, to see the file formats")
    c.add_argument("incident", choices=_NAMES)
    c.add_argument("folder", type=Path)
    args = parser.parse_args(argv)
    try:
        return {"demo": _demo, "investigate": _investigate, "bench": _bench, "export": _export}[args.command](args)
    except (SourceError, ModelError, OSError) as error:
        print(f"firstcause: {error}", file=sys.stderr)
        return 2


def _output(command: argparse.ArgumentParser, help_model: str) -> None:
    command.add_argument("--model", default="rules", help=help_model)
    command.add_argument("--html", metavar="FILE", type=Path, help="save the result as a web page")
    command.add_argument("--json", action="store_true", help="print the result as JSON")


def _connect(name: str):
    return None if name == "rules" else connect(name)


def _say(text: str) -> None:
    print(f"- {text}", file=sys.stderr)


def _demo(args: argparse.Namespace) -> int:
    alert, data = build(find(args.incident))
    _say(f"Alert on {alert.service}: {alert.title}")
    return _show(args, investigate(alert, data, _connect(args.model), tell=_say))


def _investigate(args: argparse.Namespace) -> int:
    if args.alert.is_dir():
        alert, source = load(args.alert)
    elif args.config:
        try:
            alert = Alert.read(json.loads(args.alert.read_text(encoding="utf-8")))
        except json.JSONDecodeError as error:
            raise SourceError(f"{args.alert}: {error}") from None
        source = Live(args.config, alert, args.minutes)
    else:
        raise SourceError("Give a folder with exported data, or an alert file together with --config")
    return _show(args, investigate(alert, source, _connect(args.model), tell=_say))


def _show(args: argparse.Namespace, result: Report) -> int:
    if args.html:
        args.html.write_text(report.html(result), encoding="utf-8")
        _say(f"Saved {args.html}")
    print(json.dumps(report.as_dict(result), indent=2, ensure_ascii=False) if args.json else f"\n{report.text(result)}")
    return 0 if result.solved else 1


def _bench(args: argparse.Namespace) -> int:
    def tell(score: bench.Score) -> None:
        print(f"{score.verdict:<10} {score.incident.name:<16} {score.report.cause}, {score.report.service}")

    print(f"\n{bench.summary(bench.run(_connect(args.model), tell))}")
    return 0


def _export(args: argparse.Namespace) -> int:
    save(args.folder, *build(find(args.incident)))
    print(f"Saved {args.folder}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
