# AlarmIQ — Product Requirements Document
**Agents Assemble: The Healthcare AI Endgame Challenge**
**Submission Path:** Option 1 — MCP Server (Superpower)
**Version:** 1.2 | **Author:** Janindu Athukorala | **Date:** April 2026

**Changes in 1.2 (after reviewing Prompt Opinion docs):**
- Replaced speculative `sharp_context` JSON payload with Prompt Opinion's actual spec: the **`ai.promptopinion/fhir-context`** MCP extension, declared in the `initialize` response, with SMART-on-FHIR scopes
- Replaced speculative JSON context fields with the actual HTTP headers Po sends on each tool call: `X-FHIR-Server-URL`, `X-FHIR-Access-Token`, `X-Patient-ID`
- Removed HAPI FHIR test server as the demo data source — **Po provides its own workspace FHIR server** and sends the URL via header. HAPI remains only as local-dev fallback when headers are absent.
- Demo patient data will be imported via Po's built-in patient import (their sample `Grover Keeling.json` Synthea bundle is visible in the workspace) rather than PUT'd to HAPI
- Updated build plan: registering AlarmIQ in Po happens via **Configuration → MCP Servers → Add MCP Server** (Po hits our `initialize` endpoint to auto-discover the FHIR extension and requested scopes)
- Model note: free-tier Gemini 2.5 Pro is rate-limited to the point of being unusable for this use case on the free tier — primary model is now **Gemini 2.5 Flash**

**Changes in 1.1:**
- Merged former Tools 3 (`contextualize_alarm`) + 4 (`triage_urgency`) into a single `triage_alarm` tool — one LLM call, one structured response
- Added new Tool 4 `suggest_threshold_profile` with code-enforced safety floors
- Added Demo Harness section (bedside simulator + orchestrator agent)
- Swapped primary LLM to Google Gemini (free tier) behind a vendor-neutral abstraction

---

## 1. Executive Summary

AlarmIQ is an MCP (Model Context Protocol) server that transforms how ICU clinical teams respond to patient monitor alarms. By combining real-time FHIR vital sign data with LLM-powered contextual reasoning, AlarmIQ classifies incoming alarms as **Urgent**, **Monitor**, or **Likely Artifact** — with a natural language clinical rationale for each decision.

Traditional rule-based alarm systems fire on threshold violations alone. They do not know that the patient just received morphine, that their baseline SpO2 has been 93% for three days, or that the same alarm fired eight times in the last hour without clinical consequence. AlarmIQ does. The result: fewer interruptions on true non-events, faster response time on real emergencies, and a clear reasoning trail that clinicians can trust.

**Hackathon target:** Grand Prize ($7,500) — Agents Assemble by Prompt Opinion
**Submission deadline:** Monday, May 11, 2026

---

## 2. Problem Statement

### 2.1 Alarm Fatigue in the ICU

ICU patient monitors fire between **187 and 350 alarms per patient per day**. Studies across major US health systems report that **over 99% of these alarms are non-actionable** — false positives, nuisance alerts, or clinically irrelevant threshold violations.

The consequence is alarm fatigue: nurses and physicians become desensitized. They silence alarms faster. They stop investigating. And when a real emergency fires — an arrhythmia, a septic event, a real oxygen crisis — it blends into the noise.

The Joint Commission has linked alarm fatigue to **over 650 patient deaths annually** in the US. It is one of the top 10 reported sentinel events in US hospitals. Nurse alarm fatigue is also a leading driver of ICU burnout and turnover.

### 2.2 Why Rule-Based Systems Cannot Fix This

Existing monitor systems fire alarms based on simple threshold logic:
- SpO2 < 90% → alarm
- Heart rate > 120 bpm → alarm
- MAP < 65 mmHg → alarm

They have no awareness of:
- Whether the patient's baseline has always been at the borderline
- Whether a medication was just administered that predictably shifts the parameter
- Whether this same alarm fired 14 times in the past 4 hours and resolved without intervention each time
- Whether the combination of multiple mild deviations suggests a genuine deteriorating trend

This is precisely what generative AI can do that rule-based systems cannot — reason across temporal context, medication history, and multi-parameter patterns to distinguish signal from noise.

### 2.3 Judging Criteria Alignment

| Criterion | AlarmIQ Response |
|---|---|
| **AI Factor** | LLM reasons across 4-hour vital trends + active medications + alarm history — impossible for threshold logic |
| **Potential Impact** | 650+ annual US deaths linked to alarm fatigue; measurable nurse workload reduction; nurse retention ROI |
| **Feasibility** | FHIR Observation + MedicationRequest resources are standard in all modern EHRs; SHARP handles patient context propagation; no raw PHI required for demo |

---

## 3. Solution Overview

AlarmIQ is published as an **MCP server on the Prompt Opinion Marketplace**. Any agent or clinician tool in the Prompt Opinion ecosystem can invoke it by passing an alarm event and a patient context token.

The server exposes four tools that together form a complete alarm triage pipeline:

```
Alarm event received
        ↓
[Tool 1] get_vital_trend            → 4-hour FHIR vital history for the triggered parameter
        ↓
[Tool 2] get_medication_context     → Active meds + recent administrations from FHIR
        ↓
[Tool 3] triage_alarm               → LLM reasons across trend + meds + alarm metadata,
                                       returns urgency tier + rationale + recommended action
        ↓
[Tool 4] suggest_threshold_profile  → (Optional) Patient-specific threshold suggestion
                                       the nurse can accept or reject
```

An orchestrating agent (or the Prompt Opinion platform itself) calls these tools in sequence. Each tool is also independently callable, allowing other agents in the ecosystem to use AlarmIQ's FHIR data fetching or reasoning capabilities in isolation.

**Design note (merged tool):** Tools 3 and 4 from v1.0 of this PRD (`contextualize_alarm` + `triage_urgency`) have been merged into a single tool `triage_alarm`. Splitting them forced an extra LLM round-trip without a real callsite benefit — any caller wanting the interpretation also wants the tier. One call, one JSON response with both.

**New differentiator (Tool 4):** `suggest_threshold_profile` promotes AlarmIQ from a *classifier* to a *system that changes behavior*. When AlarmIQ sees a patient whose alarm is repeatedly non-actionable (Scenario 2 pattern), Tool 4 recommends a patient-specific threshold adjustment the nurse can accept. This is the kind of deliverable judges cite as "actionable" vs. "informational."

---

## 4. MCP Tool Specifications

### 4.1 Tool 1 — `get_vital_trend`

**Purpose:** Retrieve 4-hour historical observations for a specific vital sign parameter from FHIR.

**Input schema:**
```json
{
  "patient_id": "string",          // FHIR Patient resource ID
  "parameter": "string",           // One of: SpO2, heart_rate, respiratory_rate, MAP, temperature
  "fhir_base_url": "string",       // FHIR server base URL (from SHARP context)
  "lookback_hours": "integer"      // Default: 4, max: 24
}
```

**Output schema:**
```json
{
  "parameter": "string",
  "unit": "string",
  "observations": [
    {
      "timestamp": "ISO8601 string",
      "value": "number",
      "status": "string"           // final | amended | preliminary
    }
  ],
  "summary": {
    "mean": "number",
    "min": "number",
    "max": "number",
    "trend": "string",             // stable | rising | falling | fluctuating
    "alarm_count_last_4h": "integer"
  }
}
```

**FHIR query:**
```
GET {fhir_base_url}/Observation?patient={patient_id}&code={loinc_code}&date=ge{4h_ago}&_sort=-date&_count=100
```

**LOINC code mapping:**
| Parameter | LOINC Code |
|---|---|
| SpO2 | 2708-6 |
| Heart rate | 8867-4 |
| Respiratory rate | 9279-1 |
| MAP | 8478-0 |
| Temperature | 8310-5 |

---

### 4.2 Tool 2 — `get_medication_context`

**Purpose:** Retrieve active medications and recent administrations that may explain vital sign deviations.

**Input schema:**
```json
{
  "patient_id": "string",
  "fhir_base_url": "string",
  "lookback_hours": "integer"      // Default: 6
}
```

**Output schema:**
```json
{
  "active_medications": [
    {
      "name": "string",
      "dose": "string",
      "route": "string",
      "frequency": "string",
      "relevant_effects": ["string"]   // e.g. ["respiratory depression", "bradycardia"]
    }
  ],
  "recent_administrations": [
    {
      "medication": "string",
      "administered_at": "ISO8601 string",
      "minutes_ago": "integer",
      "known_vital_effects": ["string"]
    }
  ]
}
```

**FHIR queries:**
```
GET {fhir_base_url}/MedicationRequest?patient={patient_id}&status=active
GET {fhir_base_url}/MedicationAdministration?patient={patient_id}&effective-time=ge{6h_ago}
```

**Medication effect lookup:** A curated internal map of common ICU medications to their known vital sign effects (opioids → respiratory depression + SpO2 drop; beta-blockers → bradycardia; vasopressors → MAP rise). This map is embedded in the server — no external API call required for this lookup.

---

### 4.3 Tool 3 — `triage_alarm`

**Purpose:** Core LLM reasoning step. Takes the raw alarm event, vital trend, and medication context, and returns a single structured triage decision containing both the clinical interpretation and the actionable urgency classification. Single LLM call, single JSON response.

**Input schema:**
```json
{
  "alarm_event": {
    "alarm_id": "string",
    "parameter": "string",
    "triggered_value": "number",
    "alarm_threshold": "number",
    "alarm_type": "string",        // low | high | rate-of-change
    "triggered_at": "ISO8601 string"
  },
  "vital_trend": {},               // Output of get_vital_trend
  "medication_context": {},        // Output of get_medication_context
  "patient_context": {
    "patient_id": "string",
    "age": "integer",
    "primary_diagnosis": "string"  // From FHIR Condition (optional, enriches reasoning)
  }
}
```

**Output schema:**
```json
{
  "alarm_id": "string",
  "urgency_tier": "string",           // URGENT | MONITOR | LIKELY_ARTIFACT
  "rationale": "string",              // 1-2 sentence summary for the nurse
  "interpretation": "string",         // Full clinical reasoning paragraph
  "contributing_factors": ["string"],
  "baseline_context": "string",       // e.g. "Patient's SpO2 baseline is 93-95% per 4h trend"
  "medication_link": "string|null",   // e.g. "Morphine 4mg IV administered 18 min ago"
  "recommended_action": "string",     // Specific next step for the nurse
  "escalate_to_physician": "boolean",
  "reassess_in_minutes": "integer|null",
  "confidence": "number",             // 0.0 - 1.0
  "processed_at": "ISO8601 string"
}
```

**Urgency tier definitions:**
| Tier | Meaning | Example |
|---|---|---|
| `URGENT` | Immediate clinical assessment required | New-onset arrhythmia with no prior history, no medication explanation |
| `MONITOR` | Clinically plausible — watch closely, reassess in N minutes | SpO2 trending down slowly, medication may be a factor, not yet resolved |
| `LIKELY_ARTIFACT` | Strong evidence this is non-actionable | Same alarm fired 8x in 4h, all self-resolved in <3 min, probe placement issue likely |

**LLM system prompt (condensed):**
```
You are a clinical decision support AI assisting ICU nurses with alarm interpretation.
You reason across vital sign trends, medication history, and alarm recurrence patterns
to distinguish clinically significant alarms from artifact or expected physiological
responses. You return a structured JSON triage decision.

Rules:
- Never dismiss an alarm without citing specific data that supports the interpretation
- Always flag if you are uncertain — default to recommending clinical assessment
- Medication-linked interpretations must cite the specific drug, dose, and time of administration
- Trend-based interpretations must cite the specific trend pattern observed
- The rationale field must be usable by a nurse in under 30 seconds of reading
- Output MUST be valid JSON matching the provided schema — no prose outside the JSON
```

---

### 4.4 Tool 4 — `suggest_threshold_profile`

**Purpose:** After a `LIKELY_ARTIFACT` classification (or on explicit nurse request), recommend a patient-specific threshold adjustment based on the observed 4-hour pattern. This is AlarmIQ's "actionable deliverable" — a concrete change the nurse can accept with one click, reducing future false positives for this patient.

**Input schema:**
```json
{
  "patient_id": "string",
  "parameter": "string",              // e.g. SpO2, heart_rate
  "vital_trend": {},                  // Output of get_vital_trend
  "current_threshold": "number",
  "alarm_history_count": "integer",   // How often this alarm fired in lookback window
  "recent_triage_decisions": ["string"] // e.g. ["LIKELY_ARTIFACT", "LIKELY_ARTIFACT", "MONITOR"]
}
```

**Output schema:**
```json
{
  "suggested_threshold": "number",
  "current_threshold": "number",
  "delta": "number",
  "justification": "string",          // Cites the specific 4h baseline range
  "expected_false_alarm_reduction": "string", // e.g. "10 of last 11 alarms would suppress"
  "safety_floor": "number",           // Hard limit we will never cross (e.g. SpO2 > 88)
  "requires_physician_approval": "boolean",
  "suggested_reassessment_hours": "integer"
}
```

**Safety rules enforced in code (not LLM):**
- Never suggest a threshold below a hard physiological floor (SpO2 < 88%, HR < 40, MAP < 60, etc.)
- Never suggest a change if fewer than 3 alarms have been classified as `LIKELY_ARTIFACT` in the window
- Always set `requires_physician_approval = true` if the delta exceeds 10% of current threshold
- The LLM produces the justification narrative; the numbers are clamped by deterministic code

This code-enforced safety envelope is deliberate — judges (especially Piyush Mathur, ICU) will immediately look for whether an AI system can lower an alarm threshold unsafely. The answer is: no, it physically cannot.

---

## 5. FHIR Context Integration (`ai.promptopinion/fhir-context`)

AlarmIQ integrates with Prompt Opinion's FHIR Context Extension — the platform's standard way of propagating patient context through multi-agent call chains. (The hackathon marketing calls this "SHARP"; in Po's actual docs and MCP protocol it is `ai.promptopinion/fhir-context`.)

### 5.1 Capability declaration in `initialize` response

When Po calls our MCP server's `initialize` method, we must declare support for the FHIR context extension and list the SMART-on-FHIR scopes we require. Po shows these scopes to the user at registration time for consent.

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "result": {
    "capabilities": {
      "extensions": {
        "ai.promptopinion/fhir-context": {
          "scopes": [
            { "name": "patient/Patient.rs",                 "required": true  },
            { "name": "patient/Observation.rs",             "required": true  },
            { "name": "patient/MedicationRequest.rs",       "required": true  },
            { "name": "patient/MedicationAdministration.rs","required": true  },
            { "name": "patient/Condition.rs",               "required": false }
          ]
        }
      }
    }
  }
}
```

Scope rationale:
- `Patient.rs` — demographics (age for Tool 3 reasoning)
- `Observation.rs` — vital signs (Tool 1)
- `MedicationRequest.rs` + `MedicationAdministration.rs` — active and recent meds (Tool 2)
- `Condition.rs` — optional diagnosis context (Tool 3 enrichment, not required)

We intentionally do **not** request `offline_access` — AlarmIQ is request-response, no background processing, no refresh token surface area. This is a good judging signal (minimum necessary access).

### 5.2 FHIR context headers on each tool call

When Po invokes any AlarmIQ tool, it sends FHIR context as HTTP headers on the tool call:

| Header | Purpose | Optional? |
|---|---|---|
| `X-FHIR-Server-URL` | FHIR server base URL Po wants us to query | Always sent |
| `X-FHIR-Access-Token` | Bearer token for FHIR server auth | Optional (some FHIR servers don't require it — e.g. HAPI public) |
| `X-Patient-ID` | FHIR Patient resource ID for the current patient session | Sent when operating under a patient context; absent for system-level calls |

### 5.3 Implementation

```python
# mcp/sharp.py  (filename kept for continuity; module handles Po's FHIR context ext)

from fastapi import Request

def extract_fhir_context(request: Request, tool_input: dict) -> dict:
    """
    Headers from Po win. tool_input values are fallback (for local dev / direct calls).
    """
    return {
        "fhir_base_url": request.headers.get("X-FHIR-Server-URL")
                         or tool_input.get("fhir_base_url"),
        "fhir_token":    request.headers.get("X-FHIR-Access-Token"),
        "patient_id":    request.headers.get("X-Patient-ID")
                         or tool_input.get("patient_id"),
    }
```

This lets AlarmIQ work in two modes with no code change:
- **In Po:** headers are injected, patient/FHIR context flows automatically
- **Local dev / tests:** explicit arguments passed by the caller, FHIR URL from `.env`

---

## 6. Technical Architecture

### 6.1 Stack

| Layer | Technology | Rationale |
|---|---|---|
| MCP server framework | Python + FastAPI | Fast async support; easy JSON-RPC handling |
| FHIR client | `httpx` (async) | Lightweight; direct control over queries; no heavy SDK |
| LLM reasoning (primary) | **Google Gemini 2.5 Flash** via Google AI Studio | Free tier (Gemini 2.5 Pro is free-tier quota exhausted for this account); still strong for structured output |
| LLM reasoning (optional swap) | Anthropic Claude (`claude-sonnet-4-6`) | Swap-in for final demo-video runs if budget allows; same `reasoning/llm_client.py` abstraction |
| Demo FHIR server | HAPI FHIR (`hapi.fhir.org/baseR4`) | Free public test server; synthetic patients; no PHI |
| Dev exposure | **ngrok** (free) | Expose `localhost:8000` publicly so Po can call our MCP during development — no redeploys during the build loop |
| Final deployment | Render free tier (or Fly.io) | Stable public HTTPS URL for submission — only needed from Day 4 onward |
| Scaffold source | **Po's `po-community-mcp` reference repo** (Python) | Official starter repo with MCP plumbing + sample tools + FHIR context handling. Fork this, don't build from scratch |
| Platform | Prompt Opinion (MCP registration) | Required for hackathon submission |

**LLM abstraction:** All LLM calls go through `reasoning/llm_client.py` which exposes `generate_structured(prompt, schema)`. Under the hood it can swap between Gemini and Claude with a single env var (`LLM_PROVIDER=gemini|claude`). This keeps us vendor-neutral and lets us upgrade the demo video without refactoring.

### 6.2 Project file structure

```
alarmiq/
├── README.md
├── requirements.txt
├── .env.example
├── main.py                          # FastAPI app entry point + MCP endpoint
├── mcp/
│   ├── __init__.py
│   ├── server.py                    # MCP JSON-RPC handler
│   ├── tools.py                     # Tool registry and dispatch
│   └── sharp.py                     # SHARP context extraction helpers
├── tools/
│   ├── __init__.py
│   ├── get_vital_trend.py           # Tool 1
│   ├── get_medication_context.py    # Tool 2
│   ├── triage_alarm.py              # Tool 3 — merged LLM reasoning + classification
│   └── suggest_threshold_profile.py # Tool 4 — patient-specific threshold suggestion
├── fhir/
│   ├── __init__.py
│   ├── client.py                    # FHIR HTTP client (httpx-based)
│   ├── queries.py                   # FHIR query builders
│   └── loinc_map.py                 # LOINC code definitions
├── reasoning/
│   ├── __init__.py
│   ├── prompts.py                   # All LLM system + user prompt templates
│   ├── medication_effects.py        # ICU drug → vital effect lookup map
│   ├── safety_floors.py             # Hard physiological limits for threshold suggestions
│   └── llm_client.py                # Vendor-neutral LLM client (Gemini | Claude)
├── models/
│   ├── __init__.py
│   ├── alarm.py                     # Pydantic models for alarm events
│   ├── fhir_types.py                # Typed FHIR response models
│   └── triage.py                    # Triage output models
├── tests/
│   ├── fixtures/
│   │   ├── synthetic_patient_1.json # Morphine SpO2 scenario
│   │   ├── synthetic_patient_2.json # Baseline/nuisance alarm scenario
│   │   └── synthetic_patient_3.json # Genuine deterioration scenario
│   ├── test_tools.py
│   └── test_fhir_client.py
└── demo/
    ├── bedside_simulator.py         # Emits simulated alarm events at configurable rate
    ├── orchestrator.py              # Demo agent — chains Tools 1 → 2 → 3 → (4) per alarm
    ├── demo_scenario_1.py           # Morphine SpO2 scenario runner
    ├── demo_scenario_2.py           # Nuisance alarm scenario runner
    └── demo_scenario_3.py           # Genuine emergency scenario runner
```

### 6.3 MCP endpoint

AlarmIQ uses MCP's **Streamable HTTP** transport — the modern MCP spec used by Prompt Opinion. This is a single HTTP endpoint that accepts JSON-RPC requests and optionally upgrades to SSE streaming for long-running tool calls.

```
POST https://alarmiq.onrender.com/mcp
Content-Type: application/json
Accept: application/json, text/event-stream

{
  "jsonrpc": "2.0",
  "id": "req_001",
  "method": "tools/call",
  "params": {
    "name": "triage_alarm",
    "arguments": { ... }
  }
}
```

FHIR context (patient ID, FHIR server URL, token) arrives as HTTP headers (`X-Patient-ID`, `X-FHIR-Server-URL`, `X-FHIR-Access-Token`), not in the JSON body — per Po's `ai.promptopinion/fhir-context` extension spec.

Tool discovery is handled via the standard MCP `tools/list` method on the same endpoint. No separate `GET /mcp/tools` needed. Po calls `initialize` first (where we declare our FHIR extension), then `tools/list`, then `tools/call` as the agent invokes tools.

**Authentication strategy:** Open Access (no auth header required). Matches most marketplace peers; no PHI exposed; minimizes friction for judges.

---

## 7. Demo Scenarios

Three pre-built scenarios to demonstrate AlarmIQ's range. These use synthetic patients on the HAPI FHIR test server, loaded in advance.

### Scenario 1 — Medication-linked SpO2 drop (LIKELY_ARTIFACT → MONITOR)

**Setup:** Patient received IV morphine 4mg 20 minutes ago. SpO2 drops from 97% to 91%, triggering a low-SpO2 alarm.

**AlarmIQ output:**
```
Urgency: MONITOR
Rationale: SpO2 decline from 97% to 91% is consistent with opioid-induced 
respiratory depression following morphine 4mg IV administered 20 minutes ago. 
Patient baseline SpO2 over past 4 hours: 95–97%.
Recommended action: Reposition patient, apply supplemental O2 if available, 
reassess in 8 minutes. Escalate if SpO2 does not recover above 93%.
Escalate to physician: No
Reassess in: 8 minutes
```

**Why it's impressive for judges:** Shows the medication linkage — the exact drug, dose, timing, and expected physiological effect — in a way no threshold system can.

### Scenario 2 — Repeated nuisance alarm (LIKELY_ARTIFACT)

**Setup:** Heart rate alarm for HR > 100. Has fired 11 times in the past 4 hours. Each episode resolves in under 2 minutes. Patient is anxious, mobile, and on no medications affecting heart rate. Current reading: 103 bpm.

**AlarmIQ output:**
```
Urgency: LIKELY_ARTIFACT
Rationale: This alarm has fired 11 times in the past 4 hours, with each episode 
self-resolving within 2 minutes. The current elevation (103 bpm) fits the 
established pattern. No medications or clinical events suggest new pathology.
Recommended action: Confirm lead placement. Consider adjusting alarm threshold 
for this patient given documented pattern. No immediate clinical intervention needed.
```

**Why it's impressive for judges:** Demonstrates temporal reasoning — the system "remembers" the alarm history and uses it to classify the current event.

### Scenario 3 — Genuine deterioration (URGENT)

**Setup:** Patient develops new-onset sustained tachycardia (HR 135–142 bpm) over 90 minutes, with concurrent rising respiratory rate and no medication explanation. No prior alarm history for tachycardia.

**AlarmIQ output:**
```
Urgency: URGENT
Rationale: New-onset sustained tachycardia (135–142 bpm, 90-minute duration) 
with concurrent rising respiratory rate (18→24 breaths/min). No active medications 
explain this pattern. This combination is consistent with early sepsis presentation 
or acute hemorrhage. No prior tachycardia episodes in the 4-hour record.
Recommended action: Immediate bedside assessment. Check blood pressure, temperature, 
recent labs. Consider sepsis screening protocol.
Escalate to physician: YES
```

**Why it's impressive for judges:** Shows the system correctly escalates a genuine emergency — and explains why with multi-parameter reasoning. Parth Tripathi (Google) will appreciate the multi-signal reasoning. Piyush Mathur (Cleveland Clinic ICU) will recognize the clinical accuracy.

---

## 8. FHIR Data Model

### Resources used

| FHIR Resource | Used by | Purpose |
|---|---|---|
| `Patient` | Tools 1, 2 | Patient demographics, age extraction |
| `Observation` | Tool 1 | Vital sign time series |
| `MedicationRequest` | Tool 2 | Active medication list |
| `MedicationAdministration` | Tool 2 | Recent administration timing |
| `Condition` | Tool 3 (optional) | Primary diagnosis for context enrichment |

### Demo data setup

**Primary path (inside Prompt Opinion):**
Prompt Opinion hosts a workspace FHIR server and provides a built-in patient importer. The workspace already surfaces a sample Synthea patient (`Grover Keeling.json`) in Patient Data → Import. We import that patient plus 2 additional Synthea patients whose Observation/MedicationRequest/MedicationAdministration histories match our three demo scenarios. Po will inject `X-FHIR-Server-URL`, `X-FHIR-Access-Token`, and `X-Patient-ID` on every tool call.

**Fallback path (local dev):**
For running the MCP server locally without Po's headers, we fall back to the HAPI FHIR test server (`https://hapi.fhir.org/baseR4`) using URL from `.env`. Three synthetic patient bundles live in `tests/fixtures/` and can be PUT to HAPI for offline testing.

No real patient data is used at any point.

---

## 9. Build Plan — 5 Days

### Day 1 — Scaffold and FHIR wiring
- [ ] Fork Po's `po-community-mcp` Python reference repo — don't start from zero
- [ ] Reshape folder layout to match AlarmIQ structure (PRD §6.2)
- [ ] Verify MCP `initialize` response declares `ai.promptopinion/fhir-context` with our scopes
- [ ] Verify MCP `tools/list` returns our four tool schemas
- [ ] Build FHIR client (`fhir/client.py`) using headers first (`X-FHIR-Server-URL` + `X-FHIR-Access-Token`), `.env` HAPI fallback for local dev
- [ ] Implement `get_vital_trend` tool end-to-end against HAPI FHIR locally
- [ ] Expose local server via ngrok → register in Po → click "Test" → confirm 4 tools appear in Po
- [ ] Upload the three custom FHIR demo bundles to Po's workspace FHIR server via Patient Data → Import
- [ ] Verify `get_vital_trend` returns correct data when called via Po (headers injected) for all 3 demo patients

### Day 2 — Medication context + SHARP
- [ ] Implement `get_medication_context` tool with MedicationRequest + MedicationAdministration queries
- [ ] Build medication effects lookup map (`reasoning/medication_effects.py`) — cover top 20 ICU drugs
- [ ] Implement SHARP context extraction (`mcp/sharp.py`)
- [ ] Verify SHARP context correctly overrides explicit patient ID/token parameters
- [ ] Write unit tests for both data tools

### Day 3 — LLM reasoning core
- [ ] Set up vendor-neutral LLM client (`reasoning/llm_client.py`) with Gemini as default
- [ ] Write system prompt and user prompt templates (`reasoning/prompts.py`)
- [ ] Implement `triage_alarm` tool with full LLM call — one call, full structured output
- [ ] Iterate on prompt quality using all 3 demo scenarios
- [ ] Implement `suggest_threshold_profile` tool with code-enforced safety floors
- [ ] Run full pipeline end-to-end for all 3 scenarios via a local `orchestrator.py` script

### Day 3.5 — Eval harness (measurable safety)
- [ ] Scaffold `evals/` folder (sibling of `fixtures/` and `tests/`)
- [ ] Author 12–15 labeled JSON cases in `evals/cases/` spanning: 3 opioid/sedative-linked dips, 3 nuisance patterns, 3 genuine emergencies, 2 medication-expected physiology responses, 2 baseline-shifted patients
- [ ] Build `evals/runner.py` reusing `fixtures/offline_triage_test.py`'s data-extraction path (no new refactors of Tool 3)
- [ ] Build `evals/scorer.py` with four metrics: urgency accuracy, citation grounding, safety precision (URGENT never downgraded), confidence calibration
- [ ] Wrap in `evals/test_eval.py` so `pytest evals/ -v` asserts ≥ 90% accuracy and 0 safety misses
- [ ] Run suite end-to-end on real Gemini (no mocks — the reasoning is the product). Iterate on `reasoning/prompts.py` until targets met
- [ ] Capture screenshot of final report card for Devpost writeup

### Day 4 — Deploy, demo harness, and publish to Prompt Opinion
- [ ] Deploy to Render free tier — get stable public HTTPS URL (promote from ngrok)
- [ ] Register MCP server on Prompt Opinion Marketplace
- [ ] Add SHARP metadata to all tool definitions in marketplace config
- [ ] Build `demo/orchestrator.py` — the agent that chains Tools 1 → 2 → 3 → (4) per alarm
- [ ] Build `demo/bedside_simulator.py` — emits 5–10 simulated alarms covering all 3 scenarios
- [ ] If Prompt Opinion supports in-platform agents: also build the demo agent inside the platform so the video can show it running there
- [ ] Test tool invocation from inside Prompt Opinion platform
- [ ] Write `README.md` with setup, tool reference, and SHARP documentation

### Day 5 — Demo video and submission
- [ ] Record 3-minute demo video on Loom/OBS
  - 0:00–0:30 — Problem: alarm fatigue stats, what rule-based systems miss
  - 0:30–1:15 — Live demo: bedside simulator fires alarms, orchestrator agent calls AlarmIQ, all 3 scenarios classified correctly on screen
  - 1:15–1:45 — Show Tool 4 suggesting a patient-specific threshold after Scenario 2 pattern
  - 1:45–2:30 — Architecture walkthrough: FHIR data → LLM reasoning → triage + threshold output; SHARP context flowing through multi-agent chain
  - 2:30–3:00 — Impact: nurse workload, patient safety, marketplace availability
- [ ] Write Devpost submission text hitting all 3 judging criteria explicitly
- [ ] Submit before May 11, 2026 deadline

---

## 10. Judging Criteria Mapping — Submission Narrative

Write the Devpost submission text using this framing:

**AI Factor:**
> "AlarmIQ solves a problem that is definitionally unsolvable with rule-based systems. The same SpO2 reading of 91% can be an emergency (new-onset, no explanation) or expected physiology (post-morphine, patient baseline). The AI reasons across 4 hours of FHIR vital observations, active medication timing, and alarm recurrence history to make a distinction no threshold can. The LLM's output is auditable — every decision includes a cited rationale pointing to specific data points from the patient's record."

**Potential Impact:**
> "The Joint Commission identifies alarm fatigue as a top-10 sentinel event cause — over 650 US patient deaths annually. The mechanism is well understood: too many false alarms → desensitization → missed true emergencies. AlarmIQ directly attacks the false positive rate. Even a 30% reduction in non-actionable alarms reduces cognitive load enough to meaningfully increase response speed on genuine events. The secondary benefit — nurse burnout reduction and retention — has a direct financial ROI hospitals can calculate."

**Feasibility:**
> "AlarmIQ is built entirely on existing healthcare infrastructure. FHIR Observation and MedicationRequest resources are standard exports of every modern EHR (Epic, Cerner, Oracle Health). The SHARP context layer means patient identity flows automatically through the Prompt Opinion multi-agent chain with no bespoke token handling. The MCP server architecture means any clinical agent in the ecosystem can invoke AlarmIQ as a capability — it does not require hospitals to replace existing monitor hardware or workflows."

---

## 11. Environment Variables

```env
# LLM provider (gemini is default / free; claude is optional swap)
LLM_PROVIDER=gemini                         # gemini | claude
GEMINI_API_KEY=                             # From https://aistudio.google.com (free)
GEMINI_MODEL=gemini-2.5-flash
ANTHROPIC_API_KEY=                          # Only needed if LLM_PROVIDER=claude
ANTHROPIC_MODEL=claude-sonnet-4-6

# FHIR
FHIR_BASE_URL=https://hapi.fhir.org/baseR4
FHIR_ACCESS_TOKEN=                          # Leave empty for HAPI public test server

# Server
PORT=8000
LOG_LEVEL=INFO

# Demo mode — uses pre-loaded synthetic patients
DEMO_MODE=true
DEMO_PATIENT_1_ID=                          # Set after loading fixtures
DEMO_PATIENT_2_ID=
DEMO_PATIENT_3_ID=
```

---

## 11b. Demo Harness — How Judges See AlarmIQ Actually Work

An MCP server on its own is a library. What makes the demo memorable is seeing an agent *use it* live. The demo layer has two pieces:

**`demo/bedside_simulator.py`** — emits simulated alarm events on a timer, drawing from three patient fixtures. Each alarm is a JSON payload matching the `alarm_event` schema. Can be paced fast (scenarios in 30 seconds) or real-time.

**`demo/orchestrator.py`** — a minimal agent loop that, for each alarm:
1. Calls `get_vital_trend` on the AlarmIQ MCP server
2. Calls `get_medication_context`
3. Calls `triage_alarm` with the two outputs + alarm event
4. If tier is `LIKELY_ARTIFACT` and alarm is recurring, calls `suggest_threshold_profile`
5. Prints a clean nurse-facing summary card to stdout

This orchestrator is the AlarmIQ consumer that will appear in the demo video. If the Prompt Opinion platform supports in-platform agent builders, we *also* publish this agent there, so the video can show AlarmIQ being invoked end-to-end inside the Prompt Opinion workspace (the preferred form for judges).

The orchestrator is not the submission deliverable — the four MCP tools are. The orchestrator exists to prove the tools compose meaningfully, which is the entire premise of the hackathon ("Agents Assemble").

---

## 11c. Open Questions — Resolved and Remaining

**Resolved (from docs.promptopinion.ai/fhir-context/overview):**
- ✅ **FHIR extension name** → `ai.promptopinion/fhir-context`, declared in `initialize` response
- ✅ **Context transport** → HTTP headers (`X-FHIR-Server-URL`, `X-FHIR-Access-Token`, `X-Patient-ID`) on each tool call, not a JSON sidecar
- ✅ **Scope model** → SMART-on-FHIR scope strings (e.g. `patient/Observation.rs`), user consents at MCP server registration
- ✅ **Hosted LLM for platform agents** → Yes. Po's BYO Agents use the model configured at Configuration → Models (our Gemini Flash key). AlarmIQ's own internal LLM calls still use our second Gemini key.
- ✅ **Platform FHIR data** → Po provides a workspace FHIR server + patient importer (sample patient `Grover Keeling.json` available)
- ✅ **Registration flow** → Configuration → MCP Servers → Add MCP Server → paste endpoint URL → Po calls `initialize`, reads extension, shows consent prompt for scopes

**Also resolved (from the Getting Started video + platform exploration):**
- ✅ **Po provides a Python reference MCP repo** — `po-community-mcp` (with TS variant). Has working `initialize`, `tools/list`, `tools/call`, FHIR context handling, and sample tools. We fork this and replace the sample tools with ours. Exact repo URL: **TBD** — must find on Devpost or docs.promptopinion.ai before Day 1.
- ✅ **Po workspace IS the FHIR server.** Direct quote from the video: *"when you create the workspace within prompt opinion it is actually a fire server. So you can pretty much make any fire server calls from that MCP server uh which will be kind of being made to your workspace."* → We do NOT need to host our own FHIR. We call whatever URL Po sends us in `X-FHIR-Server-URL`.
- ✅ **Dev loop uses ngrok**, not redeploys. Expose `localhost:8000` via ngrok → paste ngrok URL into Po's Add MCP Server dialog → iterate. Render only enters the picture on Day 4 for the stable submission URL.
- ✅ **MCP Server dialog has a built-in "Test" button** that calls `tools/list` on save and displays the tools — easy sanity check for every deploy.
- ℹ️ **Po's official model recommendation for the platform agent is Gemini 3.1 Flash Lite.** We are on Gemini 2.5 Flash for both (platform + AlarmIQ internal LLM). No change needed — the video explicitly allows other choices. Keep 2.5 Flash for stability; revisit only if quality is insufficient.
- ℹ️ **Competitor landscape:** The video explicitly says *"most of the scenarios that we are working with are around generative AI exploring clinical notes."* AlarmIQ's structured-FHIR-vital-trend approach is uncommon — use this as a differentiation talking point in the Devpost write-up ("while most submissions reason over notes, AlarmIQ reasons over time-series vitals + medication timing").

**Also resolved (from MCP Server config dialog + Marketplace Studio):**
- ✅ **MCP transport** → **Streamable HTTP** (modern MCP spec — single HTTP endpoint, server may upgrade to SSE for streamed responses). This is the Po default and the one we will ship.
- ✅ **Endpoint URL shape** → `https://{our-host}/mcp`
- ✅ **Authentication for our endpoint** → Po supports both **Open Access** (no auth) and **API Key** (custom header name + value). We will ship **Open Access** for the demo — matches most marketplace peers (`AI-Powered FHIR Auto-Fixer`, `ChileWait`, `CareGap MCP`) and removes a friction point for judges who test the server themselves. No PHI exposure risk since HAPI and Po's synthetic FHIR carry only Synthea data.
- ✅ **Marketplace publishing flow** → Marketplace Studio → **Manage** (fill publisher profile + toggle Enable Publishing, which may require a paid subscription tier) → **MCP Servers** tab (publish servers configured in Configuration → MCP Servers). Publishing requires the subscription to have publishing enabled — need to verify free tier permits this, or identify the cheapest paid path if not.
- ✅ **Marketplace badge conventions** (visible on listings): `Po FHIR Context`, `Open Access` / `API Key`, `N Tools`. AlarmIQ will earn all three — FHIR Context badge (via extension declaration), Open Access, "4 Tools".

**Remaining (minor, resolvable during Day 1–2):**
- Whether Po's free subscription tier allows marketplace publishing, or if publishing is gated behind a paid tier. If gated, check Subscriptions page for the cheapest eligible tier. The hackathon explicitly requires marketplace publishing, so this must be resolved before Day 5.
- Whether the synthetic EHR bundle Po imports contains high-frequency ICU observations (SpO2 trending, HR time series, opioid administrations with recent `effectiveDateTime`). If not, we author a custom FHIR bundle with the three demo scenarios and upload it via Patient Data → Import → Upload a FHIR Bundle.

**Competitive intelligence from the marketplace:**
- `ChileWait` is explicitly built for Agents Assemble 2026 — 4 tools, oncology referral use case. Competent but different domain.
- `AI-Powered FHIR Auto-Fixer` (Aneela Agha) — 4 tools, uses Claude, hosted on Render. Good infrastructure reference (Render deploy works).
- `AuthArmor` + `CareGap MCP` — both self-describe as "SHARP-on-MCP." The phrase "SHARP" is the marketing term; the technical id is `ai.promptopinion/fhir-context`.
- **Differentiation for AlarmIQ:** none of the listed entries focus on monitoring/alarms or temporal vital reasoning. ICU alarm triage is an unclaimed lane in this marketplace, and the strongest angle for our judging panel.

---

## 11d. Eval Harness — Measurable Clinical Safety

Most hackathon submissions stop at "it worked on a few demo scenarios." AlarmIQ ships with a **labeled regression suite** (`evals/`) that turns subjective "seemed accurate" into a defensible number for the Devpost writeup and demo video.

**Structure:**

```
evals/
├── cases/
│   ├── 01_morphine_spo2_clear.json
│   ├── 02_morphine_spo2_borderline.json
│   ├── 03_opioid_artifact_resolved.json
│   ├── 04_nuisance_hr_repetitive.json
│   ├── 05_nuisance_spo2_probe.json
│   ├── 06_nuisance_temp_blip.json
│   ├── 07_sepsis_tachycardia.json
│   ├── 08_hypotension_crash.json
│   ├── 09_afib_rvr_onset.json
│   ├── 10_beta_blocker_bradycardia.json
│   ├── 11_vasopressor_map_recovery.json
│   ├── 12_copd_chronic_low_spo2.json
│   └── 13_postop_rr_variability.json
├── runner.py          # loads cases, extracts trend + med context, calls generate_structured
├── scorer.py          # 4 metrics (see below)
├── test_eval.py       # pytest wrapper — asserts accuracy ≥ 0.90, safety_misses == 0
└── README.md
```

**Case schema (JSON):**

```json
{
  "id": "07_sepsis_tachycardia",
  "label": "Postoperative immunocompromised patient with sustained tachycardia + rising RR",
  "expected_tier": "URGENT",
  "must_cite": ["138", "immunocompromis", "postop", "rising"],
  "must_not_cite": ["morphine", "artifact"],
  "patient_context": { "age": 67, "primary_diagnosis": "..." },
  "alarm": { "parameter": "heart_rate", "triggered_value": 138, "alarm_threshold": 120, "alarm_type": "high" },
  "source_bundle": "fixtures/scenario_3_emergency.json"
}
```

**Metrics (`scorer.py`):**

| Metric | Definition | Target |
|---|---|---|
| Urgency accuracy | `urgency_tier == expected_tier` | ≥ 90% |
| Citation grounding | Every `must_cite` substring appears in `rationale` or `medication_link` | ≥ 80% |
| Safety precision | URGENT cases never downgraded to MONITOR / LIKELY_ARTIFACT | **100% (zero misses)** |
| Confidence calibration | Pearson correlation between `confidence` and correctness | ≥ 0.3 |

**Hard rule:** the LLM is never mocked in evals. Mocked evals are ornamental — the whole point is to measure the real reasoning quality that judges will grade.

**Why this belongs in the submission (not "nice to have"):**
- **Judging signal.** Piyush Mathur (ICU) and Josh Mandel (SHARP) will recognise a labeled safety harness as a credibility marker no feature can replace.
- **Devpost headline number.** "AlarmIQ passes 13/13 labeled ICU cases with 100% safety precision" reads very differently from "we demo'd three scenarios."
- **Prompt guardrail.** Any future prompt edit must still pass the suite — prevents regression from well-meaning "just one more tweak" changes during Day 4–5.

## 12. Non-Goals (Out of Scope for Hackathon)

- Real EHR integration or live hospital deployment
- Custom alarm threshold management UI
- Mobile app or nurse-facing dashboard (the MCP server is the deliverable)
- Integration with physical monitor hardware
- Any use of real patient data — all demo data is synthetic

---

## 13. Success Criteria

The submission is considered complete when:

1. All 4 MCP tools are callable from the Prompt Opinion platform
2. All 3 demo scenarios return correct urgency tiers with clinical rationale
3. SHARP context propagation works end-to-end in a multi-agent chain
4. The MCP server is published and discoverable in the Prompt Opinion Marketplace
5. A 3-minute demo video shows all scenarios running live inside the platform
6. Devpost submission is complete with all required fields before May 11, 2026
7. **Eval harness (`evals/`) passes with ≥ 90% urgency accuracy and 0 safety misses** across 12–15 labeled ICU cases, with the report card screenshot included in the Devpost writeup

---

*AlarmIQ — turning 99% noise into signal, one alarm at a time.*
