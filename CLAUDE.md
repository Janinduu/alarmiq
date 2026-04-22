# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

AlarmIQ is an **MCP server** (Option 1 "Superpower" path) submitted to Prompt Opinion's *Agents Assemble: The Healthcare AI Endgame Challenge*. Deadline: **2026-05-11**. Grand prize target: $7,500.

The product triages ICU patient-monitor alarms by reasoning over 4 hours of FHIR vital observations, active medications, and alarm recurrence history, returning one of `URGENT | MONITOR | LIKELY_ARTIFACT` with a cited clinical rationale.

**Read [AlarmIQ_PRD.md](AlarmIQ_PRD.md) before writing code.** It is the source of truth for tool schemas, demo scenarios, judging narrative, and the 5-day build plan. This file covers only what is not in the PRD.

## Repository state

Pre-code. The repo currently contains only the PRD and the product logo. Source layout will follow PRD §6.2 (FastAPI + Python 3.11+). No framework scaffold exists yet — do not assume files exist.

## Scaffold source

**Do not build the MCP server from scratch.** Fork **`https://github.com/prompt-opinion/po-community-mcp`** (Python flavor under `/python`). It ships `initialize`, `tools/list`, `tools/call`, FHIR context header extraction, and sample tools already wired.

Existing module layout to preserve (do not rename without cause — Po staff and other community contributors recognize these names):
- `main.py` — FastAPI entry
- `mcp_instance.py` — MCP server setup
- `mcp_constants.py` — protocol constants
- `mcp_utilities.py` — protocol helpers
- `fhir_client.py` — FHIR HTTP client
- `fhir_context.py` — FHIR Context Extension (`ai.promptopinion/fhir-context`) handling
- `fhir_utilities.py` — FHIR parsing helpers
- `tools/` — one file per tool

Day 1 work is: fork, run, register in Po via ngrok, replace sample tools with our four, declare our scopes in `fhir_context.py`. The earlier PRD §6.2 layout was speculative — the repo's actual layout takes precedence.

The FHIR Context Extension is part of a real published spec called **SHARP-on-MCP** (`https://sharponmcp.com`). When writing the Devpost submission, cite the spec by name — Josh Mandel cares about real standards, not vendor extensions.

## Po workspace is a FHIR server

Direct from Po's Getting Started video: *"when you create the workspace within prompt opinion it is actually a fire server."* This means:
- We do NOT host or provision any FHIR server.
- Our MCP tools simply call `{X-FHIR-Server-URL}/Observation?...` using the URL and bearer token Po injects per request.
- Our three custom demo-scenario FHIR bundles get uploaded via Po's Patient Data → Import → Upload a FHIR Bundle — that pushes them into Po's workspace FHIR server, and all subsequent tool calls see them naturally.

## Non-negotiable platform contracts

These come from `docs.promptopinion.ai/fhir-context/overview` and the Add-MCP-Server dialog. Any code that violates them will silently fail to register or fail to receive patient context.

- **MCP transport:** Streamable HTTP. Single endpoint `POST /mcp` accepting JSON-RPC 2.0. Client is expected to send `Accept: application/json, text/event-stream`. Do not build a second `GET /mcp/tools` endpoint — tool discovery is done via the MCP `tools/list` method on the same endpoint.
- **FHIR Context Extension:** Must declare `ai.promptopinion/fhir-context` under `capabilities.extensions` in the `initialize` response, with SMART-on-FHIR scopes (`patient/Observation.rs`, `patient/MedicationRequest.rs`, `patient/MedicationAdministration.rs`, `patient/Patient.rs`, `patient/Condition.rs`). The hackathon marketing calls this "SHARP" — same thing, technical id is `ai.promptopinion/fhir-context`.
- **Patient context arrives as HTTP headers**, not JSON body fields: `X-FHIR-Server-URL`, `X-FHIR-Access-Token`, `X-Patient-ID`. Header values always win over any values passed in tool arguments (explicit args are a local-dev fallback only).
- **Do not request `offline_access`** scope. AlarmIQ is request-response only — no background work, no refresh tokens.
- **Auth strategy for our own endpoint:** Open Access (no API key header required). Matches marketplace peers. Do not add auth middleware.

## LLM provider

- **Primary:** Google Gemini 2.5 Flash via Google AI Studio (free tier). Env var: `GEMINI_API_KEY`, `GEMINI_MODEL=gemini-2.5-flash`.
- **Gemini 2.5 Pro is free-tier quota-exhausted on this account — do not switch to it** without an explicit request. If Flash quality is insufficient for a prompt, improve the prompt before changing the model.
- All LLM calls must go through `reasoning/llm_client.py` (a vendor-neutral `generate_structured(prompt, schema)` abstraction) so Claude can be swapped in for the final demo video run without refactoring.

## Tool contract invariants

The four tools are defined in PRD §4. Two invariants that are easy to get wrong:

- **`triage_alarm` (Tool 3) is one LLM call.** An earlier design had separate `contextualize_alarm` and `triage_urgency` tools — they were merged. Do not re-split them without cause.
- **`suggest_threshold_profile` (Tool 4) safety floors are code-enforced, not LLM-enforced.** The LLM produces the justification narrative; Python code clamps the suggested threshold against hard physiological floors (SpO2 ≥ 88%, HR ≥ 40, MAP ≥ 60, etc.). Do not delegate floor enforcement to the model. Safety floors live in `reasoning/safety_floors.py`.

## FHIR data strategy

- **Production (inside Po):** Po injects its workspace FHIR server URL + token + patient ID via headers. Our FHIR client reads from there.
- **Local dev / tests:** HAPI FHIR public (`https://hapi.fhir.org/baseR4`) used as fallback from `.env`. No auth needed.
- **Demo scenarios:** Po's built-in "Import synthetic EHR bundle" loads outpatient-sparse Synthea patients — **insufficient** for ICU alarm demos. We author our own three-patient FHIR bundles (stored in `tests/fixtures/`) with minute-granularity vital observations and explicit MedicationAdministration timestamps, uploaded via Patient Data → Import → Upload a FHIR Bundle.

## Eval harness (`evals/`)

AlarmIQ ships a labeled regression suite under `evals/` — sibling of `fixtures/` and `tests/`. This is a scoring artifact for the submission, not a nice-to-have. See PRD §11d for the full spec.

Invariants:
- **Never mock the LLM in eval cases.** Same reason mocked integration tests are banned — the reasoning quality *is* the product. Mocked passes are ornamental and hide the thing judges grade.
- **Case files are JSON, not YAML.** No PyYAML dependency.
- **Safety precision is the headline metric.** A single URGENT case downgraded to MONITOR or LIKELY_ARTIFACT fails the whole suite. This is non-negotiable — it is the clinical number the Devpost writeup cites.
- **Prompt edits must keep the suite green.** Any change to `reasoning/prompts.py` during Day 4–5 must be re-validated against `pytest evals/ -v` before landing.
- **Reuse, don't refactor.** The eval runner reuses the bundle → trend → med-context extraction path from `fixtures/offline_triage_test.py`. Do not refactor Tool 3 internals just to make evals tidier.

## Commands (once scaffold exists)

These will exist after Day 1 but do not exist yet. Use them only once `main.py` and `requirements.txt` are in place.

```bash
# setup
python -m venv .venv && source .venv/Scripts/activate   # Windows bash
pip install -r requirements.txt
cp .env.example .env                                     # then fill GEMINI_API_KEY

# run dev server
uvicorn main:app --reload --port 8000

# hit the MCP endpoint locally
curl -X POST http://localhost:8000/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}'

# run tests
pytest tests/ -v
pytest tests/test_tools.py::test_triage_alarm_morphine_scenario -v   # single test

# run a demo scenario end-to-end
python demo/demo_scenario_1.py
```

## Dev loop vs final deployment

- **During build (Days 1–3):** expose the local FastAPI server via **ngrok** (`ngrok http 8000`). Paste the ngrok URL + `/mcp` into Po's Add MCP Server dialog. Iterate by restarting the Python server — ngrok URL stays stable across restarts.
- **Final submission (Day 4+):** deploy to **Render free tier** (Fly.io as backup) for a stable public HTTPS URL. Render free tier spins down after ~15 min idle — acceptable for demo, budget ~30s cold start on first request during the video.
- Do not try to develop against a deployed Render instance. The redeploy loop is too slow; ngrok + hot-reload is the correct dev workflow.

## Marketplace identity (already set)

- Publisher: Janindu Athukorala (`janindumanjuka@gmail.com`)
- Po org: `AlarmIQ` (renamed from HeHealth.ai — that was the employer label and is now only visible in the internal subscription dropdown, never public)
- Logo: `alarmiq_logo.png` in repo root
- Publishing enabled: yes

## What not to do

- Do not add `GET /mcp/tools` or any non-MCP-standard discovery endpoint.
- Do not add API-key auth to the MCP endpoint.
- Do not hardcode `https://hapi.fhir.org/baseR4` anywhere in tool code — it is a local-dev fallback only and must always be overridable by the `X-FHIR-Server-URL` header.
- Do not mock the LLM in integration tests for the triage pipeline. The reasoning quality *is* the product; mocking hides the thing we're grading.
- Do not commit the `.env` file. `.env.example` is the only environment file in version control.
- Do not widen scope into A2A agent building. This is strictly an MCP server submission (Option 1). The demo orchestrator in `demo/orchestrator.py` is a thin consumer of the MCP tools, not a published A2A agent.
