"""Score an investigator on incidents with a known cause."""

from collections.abc import Callable
from dataclasses import dataclass

from .agent import Report, investigate
from .incidents import INCIDENTS, Incident, build, shows_proof
from .models import Anthropic, OpenAI


@dataclass(frozen=True)
class Score:
    incident: Incident
    report: Report

    @property
    def verdict(self) -> str:
        """right: cause, place and key evidence. partly: only the cause. A wrong answer is worse than no answer."""
        right, got = self.incident, self.report
        if not got.solved:
            return "right" if right.cause == "unknown" else "no answer"
        if got.cause != right.cause:
            return "wrong"
        proven = shows_proof(right, [got.facts[i].text for i in got.evidence])
        return "right" if got.service == right.service and proven else "partly"


def run(model: OpenAI | Anthropic | None, tell: Callable[[Score], None] = lambda score: None) -> list[Score]:
    scores = []
    for incident in INCIDENTS:
        scores.append(Score(incident, investigate(*build(incident), model)))
        tell(scores[-1])
    return scores


def summary(scores: list[Score]) -> str:
    counts = {v: sum(s.verdict == v for s in scores) for v in ("right", "partly", "no answer", "wrong")}
    return f"{counts['right']} of {len(scores)} right, " + ", ".join(
        f"{n} {v}" for v, n in counts.items() if v != "right"
    )
