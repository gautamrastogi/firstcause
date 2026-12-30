# FirstCause

**An AI agent that investigates an alert, finds the root cause, and proves it.**

![A report: disk use climbs, then writes fail, then the alert fires](docs/report.png)

When an alert fires, someone opens five tools and pieces the story together by hand. FirstCause does that first pass: it reads the logs, traces, metrics and recent changes, follows the failure down to where it starts, and suggests a fix for a person to check.

- **No proof, no answer.** Every conclusion must point to facts the agent really looked up, from at least two kinds of evidence. Code checks this, not the model.
- **It says "unknown" when it does not know.** A wrong answer costs more than no answer.
- **Read only.** It cannot change your systems. You decide what to do.
- **Any model.** Hosted or on your own machine.
- **Measured.** Twelve built-in incidents with a known cause show how good a model really is.

## Try it, no key needed

```bash
git clone https://github.com/gautamrastogi/firstcause && cd firstcause
pip install .
firstcause demo full-disk --html report.html
```

Without a model, a few fixed rules do the work. They are the baseline a model has to beat.

## Use an AI model

```bash
export OPENAI_API_KEY=...
firstcause demo slow-poison --model openai:<model>
```

| Provider | `--model` | Set |
| --- | --- | --- |
| OpenAI | `openai:<model>` | `OPENAI_API_KEY` |
| Anthropic | `anthropic:<model>` | `ANTHROPIC_API_KEY` |
| Azure OpenAI | `azure:<deployment>` | `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_ENDPOINT` |
| Google Gemini | `gemini:<model>` | `GEMINI_API_KEY` |
| Mistral, Groq, OpenRouter | `mistral:`, `groq:`, `openrouter:` | `MISTRAL_API_KEY`, `GROQ_API_KEY`, `OPENROUTER_API_KEY` |
| Ollama, LM Studio (local, free) | `ollama:<model>`, `lmstudio:<model>` | nothing |
| Any other server with the OpenAI format | `custom:<model>` | `LLM_BASE_URL`, and `LLM_API_KEY` if needed |

The model must support tool calling. With a local model, no data leaves your machine.

## Use it on your own alerts

**From files.** Put logs, traces, metrics and changes in a folder. The first command writes an example that shows the formats.

```bash
firstcause export bad-version example/
firstcause investigate example/ --model ollama:<model>
```

**From live systems.** Write an `firstcause.toml`:

```toml
[services]                       # who calls whom
checkout = ["payments"]
payments = []

[prometheus]
url = "https://prometheus.example.com"
token_env = "PROMETHEUS_TOKEN"   # optional: the variable that holds the token

[prometheus.queries]
"error rate" = 'sum(rate(http_requests_total{service="$service",code=~"5.."}[5m]))'

[loki]
url = "https://loki.example.com"
query = '{service="$service"}'

[git]                            # where to read recent changes
payments = "../payments"
```

Describe the alert in `alert.json`:

```json
{ "title": "Orders fail", "service": "checkout", "time": "2026-03-12T14:02:00+00:00" }
```

```bash
firstcause investigate alert.json --config firstcause.toml --model openai:<model>
```

## How it works

```mermaid
flowchart LR
    A[Alert] --> B[Model picks what to look at]
    B --> C[Logs, traces, metrics, changes]
    C --> D[Short facts with ids, secrets masked]
    D --> B
    B --> E{Conclusion proven?}
    E -- no, with the reason --> B
    E -- yes --> F[Report and suggested fix]
    F --> G[A person decides]
```

The model never gets the raw data. Code first turns thousands of lines into short facts, such as "0% failed before, 48% now". That keeps the cost low, and gives each fact an id that a conclusion has to point to.

## How good is it?

```bash
firstcause bench --model <provider:model>
```

An answer is **right** only if the cause, the service and the key evidence are all correct. Several incidents have a misleading lead, such as a harmless deploy just before the alert. One log line tries to give the model orders. One incident has no answer.

| Investigator | Right | Partly | No answer | Wrong |
| --- | --- | --- | --- | --- |
| Fixed rules, no AI | 8 of 12 | 2 | 2 | 0 |

The rules fail where thinking is needed: a deploy that only causes trouble 46 minutes later, or a broken service that logs nothing itself.

## Status and limits

This is a first version. The investigation, the rules and the connections to models, Prometheus and Loki are covered by tests with stand-in servers. It has not yet been scored with real models or used on a live system.

- The incidents are made up and small. Real ones are messier, so use the score to compare models.
- Live traces are not supported yet. Traces work from files.
- Known kinds of passwords and tokens are masked before a model sees them. That is a safety net, not a guarantee.
- Text in logs can try to steer a model. It cannot make FirstCause change anything, but read the evidence before you act.

## Licence

MIT
