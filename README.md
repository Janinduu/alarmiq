# AlarmIQ

**MCP server that triages ICU patient-monitor alarms using FHIR context + LLM reasoning.**

Built for Prompt Opinion's *Agents Assemble: The Healthcare AI Endgame Challenge* (Option 1 — Superpower path). AlarmIQ classifies incoming monitor alarms as **URGENT | MONITOR | LIKELY_ARTIFACT** with a cited clinical rationale — so nurses respond to signal, not noise.

- Built on **[SHARP-on-MCP](https://sharponmcp.com/)** (Prompt Opinion's `ai.promptopinion/fhir-context` extension)
- 4 MCP tools covering the full alarm-triage pipeline
- Code-enforced safety floors (LLM cannot bypass hard physiological limits)
- **15/15 labeled cases at 100% safety precision** — full pytest eval suite included
- Runs on GitHub Models (free), Gemini (free), or Claude (paid) — one env var swap

## The problem

ICU patient monitors fire 187–350 alarms per patient per day. Over 99% are non-actionable. Desensitised nurses miss the real emergencies — alarm fatigue is linked to 650+ US deaths annually per the Joint Commission.

Threshold-only systems cannot distinguish:
- A morphine-induced SpO2 drift (expected) from sudden hypoxia (emergency)
- The 12th brief HR spike of the day (artifact) from sustained new-onset tachycardia (sepsis)
- A beta-blocker bradycardia (expected) from a new conduction block (emergency)

AlarmIQ reasons across the 4-hour vital trend + active medications + alarm recurrence to make that distinction, and returns a structured, auditable triage decision.

## Tools

| Tool | Purpose |
|---|---|
| `get_vital_trend` | 4-hour FHIR observation history for one vital + trend summary |
| `get_medication_context` | Active meds + recent administrations, enriched with known vital-sign effects |
| `triage_alarm` | **Primary tool.** Single LLM call, returns structured `urgency_tier` + rationale + recommended action + escalate flag |
| `suggest_threshold_profile` | After ≥3 `LIKELY_ARTIFACT` classifications, recommends a patient-specific alarm threshold with code-enforced safety floors |

## Local development

```bash
# Virtual environment (Windows bash)
python -m venv .venv
source .venv/Scripts/activate

# macOS / Linux
python3 -m venv .venv
source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env          # then fill GITHUB_TOKEN (or GEMINI_API_KEY)
uvicorn main:app --reload
```

Quick check:
```bash
curl -s -X POST http://localhost:8000/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```

## Eval suite

```bash
# Generate / regenerate the 15 labeled case files
python evals/build_cases.py

# Run the suite with real LLM (no mocking)
python evals/runner.py

# pytest wrapper with hard gates (safety precision + citation grounding)
pytest evals/ -v
```

Current: **15/15 exact-tier accuracy, 100% safety precision, 90% citation grounding** on `openai/gpt-4o-mini` via GitHub Models.

## Deployment

The server is deployable to any platform that serves a FastAPI app on a public HTTPS URL. `render.yaml` is included for one-click Render setup.

### Render (free tier, recommended)

1. Push this repo to GitHub.
2. New → Web Service → connect this repo.
3. Render reads `render.yaml` and configures build / start / Python version.
4. Add environment variables on the Render service page:
   - `LLM_PROVIDER=github`
   - `GITHUB_TOKEN=<your fine-grained PAT>`
   - (optionally) `GEMINI_API_KEY=<fallback>`
5. Deploy. Your public URL is `https://<service>.onrender.com`.
6. Register in Prompt Opinion: Configuration → MCP Servers → Add MCP Server → paste `https://<service>.onrender.com/mcp`.

### Demo data

Three synthetic ICU patient bundles live in `fixtures/`. Before recording a demo:

```bash
python fixtures/generate_bundles.py
# then upload the three JSONs via Patient Data -> Import -> Upload a FHIR Bundle in Po
```

Timestamps in each bundle are anchored to "now" at generation time, so regenerate before each demo session.

## Structure

```
main.py                 # FastAPI entry + MCP endpoint
mcp_instance.py         # MCP server setup, FHIR context extension, tool registration
fhir_client.py          # FHIR HTTP client (httpx)
fhir_context.py         # X-FHIR-* header extraction
fhir_utilities.py       # FHIR parsing helpers
loinc_map.py            # Vital-sign LOINC codes + safety floors
medication_effects.py   # Curated ICU drug class → vital effect map

tools/
  get_vital_trend_tool.py
  get_medication_context_tool.py
  triage_alarm_tool.py
  suggest_threshold_profile_tool.py

reasoning/
  llm_client.py         # Vendor-neutral LLM abstraction (Gemini / Claude / GitHub Models)
  prompts.py            # System + user prompt templates
  safety_floors.py      # Code-enforced threshold clamping

fixtures/
  generate_bundles.py   # Produces 3 demo-scenario FHIR Bundles with fresh timestamps
  scenario_*.json       # Generated bundles

evals/
  build_cases.py        # 15 labeled alarm cases (source of truth)
  cases/                # Generated case JSONs
  runner.py             # CLI runner + 4 metrics
  test_triage.py        # pytest suite with safety precision + citation gates
```

## Running with Docker (optional)

```bash
docker compose -f docker-compose-local.yml up python --build
# server on http://localhost:55002
```

## Acknowledgements

- Scaffold forked from [`prompt-opinion/po-community-mcp`](https://github.com/prompt-opinion/po-community-mcp) (Python flavor)
- SHARP-on-MCP spec — [sharponmcp.com](https://sharponmcp.com/)
- Synthea bundles as demo patient baseline

## License

MIT
