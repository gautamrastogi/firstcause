import json
import subprocess
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from firstcause import bench, report
from firstcause.agent import investigate
from firstcause.cli import main
from firstcause.evidence import Notebook, mask
from firstcause.incidents import INCIDENTS, build, find
from firstcause.models import Call, ModelError, Reply, connect
from firstcause.source import Alert, Live, SourceError, load, save


class Scripted:
    """A model that says what the test tells it to, and remembers what it was shown."""

    name = "scripted"

    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    def next(self, system, turns, tools):
        self.seen = turns
        return self.replies.pop(0) if self.replies else Reply("Hmm.")


def use(name, **arguments):
    return Reply("", [Call("1", name, arguments)])


def conclude(**changes):
    answer = {
        "cause": "bad_deploy",
        "service": "payments",
        "headline": "Version 2.4.0 broke payments",
        "explanation": "It reads a field that old orders do not have.",
        "evidence": ["L1", "C1"],
        "confidence": "high",
        "fix": "Roll back payments to 2.3.9.",
    }
    return use("conclude", **{**answer, **changes})


LOOK = (use("read_logs", service="payments"), use("read_changes", service="payments"))


@pytest.fixture
def case():
    return build(find("bad-version"))


@pytest.fixture
def server():
    """A small web server. Tests put answers in ``replies`` and read back what was sent."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.server.sent.append((self.path, dict(self.headers), json.loads(body) if body else None))
            status, data = self.server.replies.pop(0)
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        do_GET = do_POST

        def log_message(self, *args):
            pass

    http = HTTPServer(("127.0.0.1", 0), Handler)
    http.sent, http.replies, http.url = [], [], f"http://127.0.0.1:{http.server_port}"
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield http
    http.shutdown()


def test_model_finds_the_cause_and_points_to_evidence(case):
    result = investigate(*case, Scripted(*LOOK, conclude()))
    assert (result.cause, result.service, result.evidence) == ("bad_deploy", "payments", ["L1", "C1"])
    assert "currency" in result.facts["L1"].text and "2.4.0" in result.facts["C1"].text


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"evidence": ["L1", "M7"]}, "never looked up M7"),
        ({"evidence": ["L1"]}, "two kinds of evidence"),
        ({"evidence": []}, "two kinds of evidence"),
        ({"evidence": "L1"}, "list of ids"),
        ({"service": "billing"}, "not in the service map"),
        ({"cause": "gremlins"}, "cause must be one of"),
        ({"fix": None}, "missing: fix"),
    ],
)
def test_conclusion_without_proof_is_refused(case, changes, reason):
    model = Scripted(*LOOK, conclude(**changes), conclude())
    result = investigate(*case, model)
    assert any(reason in s for s in result.steps)
    assert result.solved, "the model may try again"


def test_gives_up_instead_of_guessing(case):
    result = investigate(*case, Scripted(*LOOK, *[conclude(evidence=["X9"])] * 50), limit=6)
    assert not result.solved
    assert "6 steps" in result.explanation


def test_mistakes_are_explained_to_the_model(case):
    model = Scripted(
        use("read_logs", service="billing"), use("delete_everything"), Reply("Let me think."), *LOOK, conclude()
    )
    assert investigate(*case, model).solved
    told = [r.text for turn in model.seen if isinstance(turn, list) for r in turn if r.failed]
    assert "Unknown service" in told[0] and "no tool called" in told[1]


def test_rules_never_give_a_confident_wrong_answer():
    scores = bench.run(None)
    assert [s.incident.name for s in scores if s.verdict == "wrong"] == []
    assert sum(s.verdict == "right" for s in scores) >= 8


def test_right_answers_exist_for_every_incident():
    """The key evidence must be reachable with the tools, or the score would be unfair."""
    for incident in INCIDENTS:
        alert, data = build(incident)
        book = Notebook(data, alert)
        texts = [
            f.text for s in data.services for k in ("logs", "spans", "metrics", "changes") for f in book.look(k, s)
        ]
        assert bench.shows_proof(incident, texts), incident.name


def test_wrong_place_or_lucky_guess_is_not_scored_as_right(case):
    incident = find("bad-version")
    look = (*LOOK, use("read_traces", service="payments"), use("read_metrics", service="web"))
    for changes, verdict in (
        ({}, "right"),
        ({"service": "checkout"}, "partly"),
        ({"evidence": ["T1", "M1"]}, "partly"),
        ({"cause": "disk_full"}, "wrong"),
        ({"cause": "unknown"}, "no answer"),
    ):
        assert bench.Score(incident, investigate(*case, Scripted(*look, conclude(**changes)))).verdict == verdict


def test_one_early_failure_is_not_the_start_of_the_trouble(case):
    alert, data = case
    next(s for s in data.spans if s["service"] == "payments")["ok"] = False
    (fact,) = Notebook(data, alert).look("spans", "payments")
    assert fact.time > datetime(2026, 3, 12, 13, 50, tzinfo=UTC)


@pytest.mark.parametrize(
    "text",
    [
        "password=hunter2hunter2",
        "Authorization: Bearer abc.def",
        "postgres://app:hunter2@db/x",
        "key sk-abcdefghijklmnop",
    ],
)
def test_secrets_never_reach_the_model(case, text):
    alert, data = case
    data.logs.append({"time": alert.time.isoformat(), "service": "payments", "level": "error", "message": text})
    model = Scripted(*LOOK, conclude())
    investigate(alert, data, model)
    shown = str(model.seen)
    assert "***" in shown
    assert not any(secret in shown for secret in ("hunter2", "abc.def", "abcdefghijklmnop"))


def test_masking_leaves_normal_text_alone():
    assert mask("Token bucket is empty, 12 requests dropped") == "Token bucket is empty, 12 requests dropped"


def test_openai_format(server, monkeypatch, case):
    monkeypatch.setenv("LLM_BASE_URL", server.url)
    monkeypatch.setenv("LLM_API_KEY", "k")

    def answer(turn):
        calls = [{"id": c.id, "function": {"name": c.name, "arguments": json.dumps(c.arguments)}} for c in turn.calls]
        return 200, {"choices": [{"message": {"content": None, "tool_calls": calls, "signature": "s1"}}]}

    model = connect("custom:my-model")
    model.wait = 0
    server.replies += [(429, {}), *map(answer, (*LOOK, conclude()))]
    assert investigate(*case, model).solved
    path, headers, body = server.sent[-1]
    assert (path, headers["Authorization"], body["model"]) == ("/chat/completions", "Bearer k", "my-model")
    assert [m["role"] for m in body["messages"]] == ["system", "user", "assistant", "tool", "assistant", "tool"]
    assert "currency" in body["messages"][3]["content"]
    assert body["messages"][2]["signature"] == "s1", "some models refuse their own message without it"


def test_anthropic_format(server, monkeypatch, case):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")

    def answer(turn):
        return 200, {
            "content": [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments} for c in turn.calls]
        }

    model = connect("anthropic:my-model")
    model.address = server.url
    server.replies += map(answer, (*LOOK, conclude()))
    assert investigate(*case, model).solved
    path, headers, body = server.sent[-1]
    assert path == "/messages" and headers["X-Api-Key"] == "k"
    assert body["tools"][0]["input_schema"]["required"] == ["service"]
    assert body["messages"][2]["content"][0]["type"] == "tool_result"


def test_provider_errors_are_clear(server, monkeypatch, case):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ModelError, match="Set OPENAI_API_KEY"):
        connect("openai:x")
    with pytest.raises(ModelError, match="provider:model"):
        connect("gpt")
    monkeypatch.setenv("LLM_BASE_URL", server.url)
    server.replies.append((401, {"error": "bad key"}))
    with pytest.raises(ModelError, match=r"401.*bad key"):
        investigate(*case, connect("custom:x"))


def test_live_systems(server, tmp_path):
    alert = Alert("Slow", "web", datetime(2026, 3, 12, 14, 2, tzinfo=UTC))
    second = alert.time.timestamp()
    repo = tmp_path / "web"
    dates = {"GIT_AUTHOR_DATE": "2026-03-12T13:40:00Z", "GIT_COMMITTER_DATE": "2026-03-12T13:40:00Z"}
    who = {k: "x" for k in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")}
    for command in (["init", "-q", str(repo)], ["-C", str(repo), "commit", "-q", "--allow-empty", "-m", "New footer"]):
        subprocess.run(
            ["git", "-c", "core.hooksPath=", *command], check=True, env={"PATH": "/usr/bin:/bin", **dates, **who}
        )
    config = tmp_path / "firstcause.toml"
    config.write_text(
        f'[services]\nweb = []\n[prometheus]\nurl = "{server.url}"\n[prometheus.queries]\n'
        f'"error rate" = \'errors{{s="$service"}}\'\n'
        f'[loki]\nurl = "{server.url}"\n[git]\nweb = "{repo}"\n'
    )
    values = [[second - 60 * m, "0" if m > 5 else "9"] for m in range(30, 0, -1)]
    server.replies += [
        (200, {"data": {"result": [{"metric": {}, "values": values}]}}),
        (200, {"data": {"result": [{"stream": {"level": "error"}, "values": [[str(int(second * 1e9)), "boom"]]}]}}),
        (500, {}),
    ]
    source = Live(config, alert)
    book = Notebook(source, alert)
    assert "reached 9" in book.look("metrics", "web")[0].text
    assert "errors%7Bs%3D%22web%22%7D" in server.sent[0][0]
    assert "boom" in book.look("logs", "web")[0].text
    assert "22 minutes before the alert: New footer" in book.look("changes", "web")[0].text
    assert book.look("spans", "web") == []
    with pytest.raises(SourceError, match="Could not read loki"):
        Live(config, alert).get("logs", "web")


def test_exported_folder_gives_the_same_answer(tmp_path, case, capsys):
    save(tmp_path / "case", *case)
    assert load(tmp_path / "case") == case
    page = tmp_path / "page.html"
    assert main(["investigate", str(tmp_path / "case"), "--json", "--html", str(page)]) == 0
    assert json.loads(capsys.readouterr().out)["cause"] == "bad_deploy"
    assert "payments 2.4.0 broke payments" in page.read_text()


def test_command_line_reports_problems(tmp_path, capsys):
    assert main(["demo", "no-answer"]) == 1
    assert main(["investigate", str(tmp_path)]) == 2
    assert "no alert.json" in capsys.readouterr().err


def test_page_escapes_everything(case):
    evil = "<script>alert(1)</script>"
    alert, data = case
    data.logs.append({"time": alert.time.isoformat(), "service": "payments", "level": "fatal", "message": evil})
    model = Scripted(*LOOK, conclude(evidence=["L1", "L2", "L3", "C1"], headline=evil, ruled_out=[evil]))
    assert "<script>" not in report.html(investigate(alert, data, model))
