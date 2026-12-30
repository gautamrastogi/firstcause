"""The result as text, and as a web page with a picture of what happened when."""

from datetime import datetime, timedelta
from html import escape

from .agent import CAUSES, Report
from .evidence import Fact

_NAMES = {"logs": "Log", "spans": "Trace", "metrics": "Metric", "changes": "Change"}


def text(report: Report) -> str:
    lines = [report.headline]
    if report.solved:
        lines.append(f"  Cause       {CAUSES[report.cause]}, in {report.service}")
        lines.append(f"  Confidence  {report.confidence}")
    if report.explanation:
        lines += ["", report.explanation]
    if report.evidence:
        lines += ["", "Evidence", *(f"  {report.facts[i].line()}" for i in report.evidence)]
    for title, value in (("Suggested fix", report.fix), ("How to check", report.check)):
        if value:
            lines += ["", title, f"  {value}"]
    if report.ruled_out:
        lines += ["", "Ruled out", *(f"  {x}" for x in report.ruled_out)]
    return "\n".join(lines)


def as_dict(report: Report) -> dict:
    names = ("cause", "service", "headline", "explanation", "confidence", "fix", "check", "ruled_out", "model", "steps")
    proof = [{"id": i, "fact": report.facts[i].text, "service": report.facts[i].service} for i in report.evidence]
    return {**{n: getattr(report, n) for n in names}, "evidence": proof}


def html(report: Report) -> str:
    e = escape
    proof = [report.facts[i] for i in report.evidence]
    items = "".join(
        f"<li><b>{_NAMES[f.kind]}, {e(f.service)}</b>{f' at {f.time:%H:%M}' if f.time else ''}<p>{e(f.text)}</p></li>"
        for f in proof
    )
    side = "".join(f"<h2>{t}</h2><p>{e(v)}</p>" for t, v in (("Do now", report.fix), ("Then check", report.check)) if v)
    if report.ruled_out:
        side += "<h2>Ruled out</h2><ul>" + "".join(f"<li>{e(x)}</li>" for x in report.ruled_out) + "</ul>"
    steps = "".join(f"<li>{e(s)}</li>" for s in report.steps)
    cause = f"{CAUSES[report.cause].capitalize()}, in {report.service}. " if report.solved else ""
    who = "fixed rules, no AI" if report.model == "rules" else report.model
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(report.headline)}</title><style>{_STYLE}</style></head><body>
<header><p>{e(report.alert.service)} alert at {report.alert.time:%H:%M}: {e(report.alert.title)}</p>
<h1>{e(report.headline)}</h1><p>{e(cause)}Confidence: {e(report.confidence)}.</p></header>
{_picture(report, proof)}
<main><section><h2>What happened</h2><p>{e(report.explanation)}</p><h2>Evidence</h2><ol>{items}</ol></section>
<aside>{side}</aside></main>
<footer><details><summary>{len(report.steps)} steps, by {e(who)}</summary><ol>{steps}</ol></details>
<p>FirstCause only reads. A person decides what to change.</p></footer></body></html>
"""


def _picture(report: Report, proof: list[Fact]) -> str:
    """One lane per fact on a shared clock, so the order of events is visible at a glance."""
    timed = sorted((f for f in proof if f.time), key=lambda f: f.time)
    if not timed:
        return ""
    end = report.alert.time
    span = max(end - timed[0].time, timedelta(minutes=8)) * 1.35
    left, right, lane = 40, 960, 58
    height = 50 + lane * len(timed)

    def x(time: datetime) -> float:
        return round(right - (end - time) / span * (right - left), 1)

    parts = [f'<line class="alert" x1="{right}" x2="{right}" y1="12" y2="{height - 26}"/>']
    parts.append(f'<text class="alert" x="{right - 8}" y="{height - 6}" text-anchor="end">alert {end:%H:%M}</text>')
    for i, f in enumerate(timed):
        top = 14 + i * lane
        base, start = top + 40, x(f.time)
        if f.points:
            shown = [(t, v) for t, v in f.points if end - span <= t <= end]
            low, high = min(v for _, v in shown), max(v for _, v in shown)
            level = {t: round(base - (v - low) / ((high - low) or 1) * 22, 1) for t, v in shown}
            dots = " ".join(f"{x(t)},{y}" for t, y in level.items())
            base = level[f.time]
            parts.append(f'<polyline points="{dots}"/>')
        else:
            parts.append(f'<line class="lane" x1="{left}" x2="{start}" y1="{base}" y2="{base}"/>')
            parts.append(f'<line class="after" x1="{start}" x2="{right}" y1="{base}" y2="{base}"/>')
        parts.append(f'<circle class="{f.kind}" cx="{start}" cy="{base}" r="6"/>')
        label = f"{f.time:%H:%M} {_NAMES[f.kind].lower()}, {f.service}: {f.label}"
        label = label if len(label) < 90 else label[:88] + "\u2026"
        anchor, place = ("end", start + 6) if start > 520 else ("start", start - 6)
        parts.append(f'<text x="{place}" y="{top + 12}" text-anchor="{anchor}">{escape(label)}</text>')
    return (
        f'<figure><svg viewBox="0 0 1000 {height}" role="img" aria-label="The evidence in order of time">'
        f"{''.join(parts)}</svg></figure>"
    )


_STYLE = """
:root{color-scheme:light;--ink:#1c2340;--soft:#5a6180;--line:#cfd4e4;--sky:#eef1f9;--alarm:#c4282b;--change:#7a3fc4}
*{box-sizing:border-box}
body{margin:0;color:var(--ink);background:#fff;font:1.0625rem/1.55 "Segoe UI",system-ui,"Open Sans",sans-serif}
header,main,footer{max-width:66rem;margin:0 auto;padding:0 1.5rem}
header{padding-top:2.75rem}header p{margin:0;color:var(--soft)}
h1{font-size:clamp(1.7rem,4vw,2.6rem);line-height:1.15;letter-spacing:-.015em;margin:.5rem 0 .75rem;text-wrap:balance}
h2{font-size:1.15rem;margin:0 0 .35rem}
figure{margin:2rem 0;padding:1.25rem 0;background:var(--sky);overflow-x:auto}
svg{display:block;width:100%;min-width:44rem;max-width:66rem;margin:0 auto;font-size:15px}
svg text{fill:var(--ink)}svg line,svg polyline{fill:none;stroke:var(--line);stroke-width:2}
svg polyline,svg .after{stroke:var(--ink)}svg .alert{stroke:var(--alarm)}
svg text.alert{stroke:none;fill:var(--alarm);font-weight:600}
circle{fill:var(--ink)}circle.changes{fill:var(--change)}
main{display:grid;grid-template-columns:3fr 2fr;gap:3.5rem}main section>p{margin-top:0}
ol,ul{margin:0;padding-left:1.25rem}li{margin-bottom:.85rem}
li p{margin:.1rem 0 0;color:var(--soft);overflow-wrap:anywhere}
aside>*{margin-bottom:.35rem}aside p{margin:0 0 1.75rem}
footer{margin-top:2.5rem;padding-top:1rem;padding-bottom:3rem;color:var(--soft)}
summary{cursor:pointer}
summary:focus-visible{outline:3px solid var(--change);outline-offset:3px}
details ol{margin-top:.75rem}details li{margin:0}
@media(max-width:46rem){main{grid-template-columns:1fr;gap:2rem}}
"""
