# Night Watch

Night Watch is a Python API for Byte City's banking-night fraud-detection
challenge. It accepts sequenced banking events, evaluates configurable
natural-language rules against event and session history, and returns a
deterministic `APPROVE`, `HOLD`, or `DECLINE` response.

The Gemini model is used only as a **rule-language compiler fallback**. It does
not make transaction decisions: rules are compiled into a validated condition
tree and evaluated by Night Watch's regular Python code.

## What it does

- Validates event JSON and the event-specific fields before processing.
- Keeps an independent in-memory ledger and event history for each session.
- Orders events by sequence number, buffers out-of-order arrivals until a gap
  deadline, and makes exact retries idempotent.
- Compiles enabled rules with a deterministic parser first, then uses Gemini
  only for rules the parser cannot faithfully represent.
- Computes supported event and historical facts, evaluates compiled conditions,
  and returns matched rules, reason codes, actions, balance, and an explanation.
- Applies hold, analyst-verdict, account-freeze, and internal-transfer behavior
  in the session ledger.

## Architecture

```mermaid
flowchart TD
    A["POST /decide"] --> B["Strict JSON parsing and event validation"]
    B --> C["SessionStore"]
    C --> D["Per-session sequence, retry, and lock handling"]
    D --> E{"Event"}
    E -->|"SESSION_START / RULES_UPDATE"| F["Compile enabled rules concurrently"]
    F --> G["Deterministic rule parser"]
    G -->|"Unsupported or ambiguous rule"| H["Gemini rule compiler"]
    H --> I["Validate structured condition tree"]
    I --> J["Compiled rules"]
    G --> J
    E --> K["Process event"]
    J --> K
    K --> L["Compute current and historical facts"]
    L --> M["Evaluate rules and update in-memory ledger"]
    M --> N["JSON acknowledgement or decision"]
```

### Request and session lifecycle

`main.py` exposes `GET /health` and `POST /decide`. The request handler rejects
malformed JSON, including non-standard JSON constants, then delegates field and
event-type validation to `app/models.py`. Event timestamps use the Byte City
`+06:00` format. A `SESSION_START` must use sequence 1.

`app/session.py` owns `SessionStore` and the per-session state. It serializes
work with a session lock, processes the next expected sequence, buffers
out-of-order events until the configured gap timeout, and caches processed
responses. Repeating the same sequence and payload returns the original
response; reusing a sequence number with a different payload is rejected.
When an event reaches its turn, its timestamp must be later than the previous
processed event's; an invalid timestamp returns `400 INVALID_FIELD` without
consuming its sequence number.
Retries are idempotent when `session_id`, `seq`, and all event payload fields
match; `received_at` may differ. Reusing the sequence with any other payload
difference returns `409 PAYLOAD_MISMATCH`.

### Rule compilation and evaluation

`app/compiler.py` parses supported natural-language rules without an AI model.
If it cannot safely represent a rule, `app/llm_compiler.py` sends the rule text
to **Gemini 3.5 Flash-Lite** through Google's Gen AI Python SDK. Quoted literals
are masked before the request and restored afterwards. The model must return a
strict structured condition tree; the service validates its shape and
operators before the rule can be used. Compilation results are cached, duplicate
in-flight compilation is shared, and Gemini calls are bounded by a timeout and
concurrency limit. If a rule still cannot be compiled, the session start or
rules update fails instead of applying an uncompiled rule.
Compiler facts are restricted to the event fields, built-ins and expanded
history features listed in the rule-language keyword table; unrecognized facts
are treated as missing.

`app/features.py` computes supported facts from the current event and session
history, including time-window counts, sums, maxima, distinct entities, and
elapsed-time facts. `app/engine.py` evaluates the resulting conditions in
priority and ID order. Among matched rules, `DECLINE` takes precedence over
`HOLD`, which takes precedence over `APPROVE`; `reason_codes` includes only
reasons from matched rules with the winning decision. The engine applies the
challenge's stop rules, updates balances and holds, and constructs the response.

### State and deployment boundary

Session state is held in process memory; it is not shared across instances or
persisted to disk. A process restart loses sessions, and routing one session to
multiple instances can split its state. The included Cloud Run example uses one
minimum and maximum instance to reduce that risk, but it does not make the
service durable or guarantee availability. Production use that needs reliable
session continuity should replace the in-memory store with shared durable
storage and appropriate coordination.

## API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Returns `{"status":"ok"}` when the process is responding. |
| `POST` | `/decide` | Validates and processes one Byte City event. |

The `POST /decide` request and response schemas are defined by the Byte City
specification and exercised by the replay fixture in
[`tests/fixtures/night-watch-night-0.json`](tests/fixtures/night-watch-night-0.json).
Interactive OpenAPI documentation is disabled in the service.

## Requirements and local setup

- Python 3.12 or newer
- A Google Gemini credential for rules that need the AI fallback:
  - Vertex AI with Application Default Credentials and
    `GOOGLE_CLOUD_PROJECT`, or
  - a `GEMINI_API_KEY` for local testing

Create an environment and install the runtime dependencies:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

For Vertex AI, configure your project and Application Default Credentials
(the identity needs `roles/aiplatform.user`):

```bash
export GOOGLE_CLOUD_PROJECT="your-google-cloud-project"
export GOOGLE_CLOUD_LOCATION="global"
gcloud auth application-default login
```

Alternatively, export `GEMINI_API_KEY` instead of configuring Vertex AI. Keep
credentials out of source control; `.env` files are ignored by Git.

To manually check Gemini model access with an interactive prompt, run:

```bash
python scripts/try_gemini.py
```

Choose one or more listed models, then enter a prompt (or press Enter to use
the default `Reply with exactly OK.`). This is an optional diagnostic utility;
it is separate from the API service and does not participate in transaction
decisions.

Start the API:

```bash
uvicorn main:app --host 0.0.0.0 --port 8080
```

Check that it is responding:

```bash
curl http://localhost:8080/health
```

The deterministic rule compiler does not need Gemini for rules it supports. If
Gemini is unavailable and a rule requires the fallback compiler, the request
that starts or updates that ruleset returns `422 COMPILATION_FAILED`.

## Tests and replay

Install the development dependencies and run the test suite:

```bash
pip install -r requirements-dev.txt
python -m pytest
```

To replay the supplied event scenario against a running service:

```bash
python scripts/replay_night.py http://localhost:8080
```

The replay script also accepts a deployed base URL. Each run uses fresh session
IDs and writes its output under `test-results/`.

## Deploy to Google Cloud Run

With the Google Cloud CLI installed and a billing-enabled project selected:

```bash
gcloud run deploy night-watch --source . --region asia-southeast1 \
  --allow-unauthenticated --no-cpu-throttling --min-instances 1 \
  --max-instances 1 --concurrency 300 --cpu 2 --memory 1Gi
```

This configuration can incur charges while idle because it keeps a minimum
instance running with CPU allocated. Review the Cloud Run settings and pricing
for your project before deploying.

## Technology and credits

- **API and server:** [FastAPI](https://fastapi.tiangolo.com/) and
  [Uvicorn](https://www.uvicorn.org/).
- **AI rule compilation:** Google's **Gemini 3.5 Flash-Lite**, accessed through
  the [Google Gen AI Python SDK](https://github.com/googleapis/python-genai).
  The model is a compilation fallback only; Python validates and executes the
  compiled rules.
- **Testing:** [pytest](https://pytest.org/) and
  [HTTPX](https://www.python-httpx.org/).
- **Container and hosting:** [Docker](https://www.docker.com/) and
  [Google Cloud Run](https://cloud.google.com/run).
- **Challenge source material:** the included
  [Night Watch problem statement](docs/night-watch-problem-statement.pdf) and
  [rule language](docs/night-watch-rule-language.pdf) describe the behavior
  implemented by this project.

### AI assistance disclosure

[GitHub Copilot](https://github.com/features/copilot) assisted with development
and preparation of this repository, including this README. No specific
development-model name is claimed here. The runtime AI model used for fallback
rule compilation is Gemini 3.5 Flash-Lite, provided by Google.

The supplemental Gemini HTTP adapter in `integrations/gemini/` is separate from
the `main.py` service and is not included in the Docker image. Its
`scripts/try_gemini.py` utility can be used for manual model checks; those
optional models are not part of Night Watch's transaction-decision path.
