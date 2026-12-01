# AI Agent Playbook: Building Cleaning Coordinator

This guide explains how an AI agent should operate this repository to coordinate volunteer building cleaning schedules via MCP tools or the CLI.

---

## System Overview

Each active cleaning month (cycle) recruits a configurable target of households (default **3–5**) for each cleaning day (default **Saturday** at **8:30am**). All organization-specific defaults live in `config.json` (falling back to `DEFAULT_CONFIG` in `cleaning.py`).

### Repository Files

| File | Git Status | Purpose |
| :--- | :--- | :--- |
| `config.json` | **Ignored** | Local organization settings (`building_name`, `cleaning_time`, `salutation_style`, templates). |
| `directory.csv` / `ward_directory.csv` | **Ignored** (PII) | Raw member directory export (see `directory.sample.csv`). |
| `cleaning_tracker.csv` | **Ignored** (PII) | Master household roster with contacts, priorities, salutations, `Prefer_Secondary`, and `Exclude`. |
| `cleaning_history.csv` | **Ignored** (PII) | Historical log of who actually helped (deduplicated per household + date). |
| `cleaning_cycle_YYYY_MM.csv` | **Ignored** (PII) | Monthly outreach tracking file. |
| `cleaning.py` | Tracked | Core logic, config loader, and CLI. |
| `mcp_server.py` | Tracked | FastMCP stdio server exposing coordinator tools. |
| `server.py` / `index.html` | Tracked | Local FastAPI web dashboard (default port `7009`). |
| `openmessage_wrapper.sh` | Tracked | Generic wrapper to start an OpenMessage SMS/MCP gateway. |

---

## MCP Tools (`mcp_server.py`)

Prefer calling these tools directly when connected to `cleaning-coordinator`:

- `get_config()` — Inspect building name, cleaning day/time, target household counts, salutation style, and templates.
- `init_tracker()` — Sync `cleaning_tracker.csv` from the directory CSV while preserving exclusions, salutations, and contact preferences.
- `create_cycle(year_month, force=False)` — Create `cleaning_cycle_YYYY_MM.csv`.
- `get_cycle_status(saturday_date=None, cycle_month=None)` — Overview of all dates (plus flexible `TBD` asks) or details for one date.
- `get_suggestions(saturday_date, limit=15)` — Ranked candidates with contact, phone, `+1` MCP phone, household size, roles, score, and flags.
- `compose_message(saturday_date, household)` — Tailored SMS text and `+1` phone number (accepts concrete `YYYY-MM-DD` or flexible `YYYY-MM-TBD`).
- `record_outreach(saturday_date, household, notes="")` — Mark household as `asked` (concrete date or `YYYY-MM-TBD`).
- `update_status(saturday_date, household, status, notes=None)` — Update to `pending`, `asked`, `confirmed`, `declined`, or `no_response`.
- `assign_saturday(from_date, household, to_saturday, status="confirmed", notes=None)` — Move a flexible `YYYY-MM-TBD` ask to a concrete date once the volunteer replies.
- `record_attendance(saturday_date, household)` — Append to `cleaning_history.csv` and ensure cycle status is `confirmed`.
- `exclude_household(household, reason="")` / `unexclude_household(household)` — Manage exclusions.
- `set_prefer_secondary(household, prefer=True)` — Prefer texting the secondary contact.
- `set_salutation(household, salutation="")` — Save a custom salutation (e.g., first name for close friends).
- `search_households(query="")` — Search/list households in the tracker.
- `get_cleaning_history()` — Review past cleaning attendance.

---

## Recommended Agent Workflow

```mermaid
graph TD
    A[Read config & sync directory] --> B[Create monthly cycle]
    B --> C{Outreach mode}
    C -- Flexible batch --> D[Compose & preview YYYY-MM-TBD messages]
    C -- Fill specific date --> E[Run get_suggestions for target date]
    E --> F[Review top 8-10 candidates with user]
    D --> G[Get user confirmation before texting]
    F --> G
    G --> H[Send SMS via OpenMessage MCP]
    H --> I[Record ask via record_outreach]
    I --> J[Monitor replies: assign_saturday or update_status]
    J --> K{Minimum target confirmed?}
    K -- No --> E
    K -- Yes --> L[Ready for cleaning day]
    L --> M[Record attendance after cleaning]
```

### Guardrails for Agents
1. **Always preview before sending**: Show the exact recipient names, phone numbers, and composed message text to the user and get explicit confirmation before sending SMS messages.
2. **Use exact household names**: Always pass the full household name (e.g. `"Smith, John & Jane"`) whenever multiple households share a surname; ambiguous partial matches intentionally raise an error to prevent contacting the wrong family.
3. **Never leak PII to git**: Never commit CSV files or `config.json`; verify `git status` before creating commits.
4. **Capture preferences**: When a user mentions they text someone by first name, call `set_salutation`; if a spouse prefers texts, call `set_prefer_secondary`; if a household is permanently unavailable, call `exclude_household` with a reason. All three persist across future `init_tracker()` syncs.
