# Building Cleaning Coordinator

A lightweight, local-first Python CLI, web dashboard, and [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) server for coordinating volunteer building cleaning schedules at the household level.

Works out of the box for **churches/wards, community centers, co-ops, HOAs, schools, or volunteer organizations** — with fair cross-cycle rotation, flexible monthly outreach, custom salutations, and optional SMS automation via [OpenMessage](https://github.com/MaxGhenis/openmessage).

---

## Features

- **Fair Rotation Across Cycles**: Ranks households using active volunteer roles, household size, recency-weighted cleaning history, prior-cycle outreach, and deterministic per-cycle rotation (no more asking the `A`–`C` households first every quarter).
- **Specific-Date & Flexible Monthly Outreach**: Ask households for a specific date (`2026-12-05`) or send open-ended monthly outreach (`2026-12-TBD`, *"is there a Saturday this month you could help?"*) and assign them to a specific date with one click when they reply.
- **Directory Sync That Preserves Overrides**: Re-importing an updated member directory CSV preserves exclusions (e.g., organizer, permanently unavailable), `Prefer_Secondary` contact preferences, and custom per-household salutations.
- **Configurable for Any Organization**: Customize building name, cleaning day/time, target household counts, salutation style (`first_name`, `brother_sister`, `mr_ms`, `full_name`), message templates, and scoring weights via `config.json`.
- **Three Interfaces**:
  - **CLI** (`cleaning.py`) for fast terminal workflows
  - **Local Web Dashboard** (`server.py` on port `7009`) with dark-mode cards, flexible outreach assignment, directory management, and cleaning history
  - **MCP Server** (`mcp_server.py`) so AI agents can coordinate scheduling and outreach directly
- **Local-First & Privacy-Safe**: All member directories, trackers, histories, and local config are `.gitignore`d and stay strictly on your machine.

---

## Quick Start

### 1. Install dependencies

Using [uv](https://docs.astral.sh/uv/) (recommended):
```bash
uv sync
```

Or with pip:
```bash
pip install fastapi mcp uvicorn
```

### 2. Configure (optional)

Copy `config.example.json` to `config.json` (gitignored) and customize for your building:

```bash
cp config.example.json config.json
```

#### Example: Church / Ward Preset (`config.json`)
```json
{
  "app_title": "Church Cleaning Coordinator",
  "app_subtitle": "Ward household outreach & scheduling",
  "building_name": "the church",
  "cleaning_time": "8:30am",
  "cleaning_day": "Saturday",
  "min_households": 3,
  "ideal_households": 5,
  "directory_file": "ward_directory.csv",
  "salutation_style": "brother_sister",
  "priority_flag_label": "has callings"
}
```

### 3. Add your directory CSV & initialize

Place your directory CSV in the project root as `directory.csv` (or `ward_directory.csv`, or whatever `directory_file` is set to in `config.json`). See [`directory.sample.csv`](directory.sample.csv) for the supported columns:

- **Supported columns**: `Household` (or `Family`/`Group`), `Household Last Name` (or `Last Name`), `Name` (or `First Name`), `Role` (`Adult`/`Spouse`/`Child`, optional), `Phone`, `Roles` (or `Callings`/`Responsibilities`/`Active`), `Address` (optional), `Email` (optional).
- UTF-8 BOM exports (common from LCR and spreadsheet tools) are handled automatically.

Initialize or sync the household tracker:
```bash
uv run python cleaning.py init
```

### 4. Start a monthly cycle & coordinate

```bash
# Create a cycle for December 2026
uv run python cleaning.py new-cycle 2026-12

# Get ranked suggestions for a specific Saturday
uv run python cleaning.py suggest 2026-12-05

# Preview a tailored message (specific date OR flexible monthly ask)
uv run python cleaning.py compose 2026-12-05 "Smith, John & Jane"
uv run python cleaning.py compose 2026-12-TBD "Smith, John & Jane"

# Record outreach & track responses
uv run python cleaning.py ask 2026-12-TBD "Smith, John & Jane"
uv run python cleaning.py assign 2026-12-TBD "Smith, John & Jane" 2026-12-12 confirmed

# Or update status directly
uv run python cleaning.py update 2026-12-05 "Brown, Mary" confirmed --notes "Bringing supplies"

# After cleaning day, record attendance to feed fair rotation for future cycles
uv run python cleaning.py record 2026-12-05 "Brown, Mary"
```

---

## Web Dashboard

Start the local web UI (defaults to `http://127.0.0.1:7009`):
```bash
uv run python server.py
```

---

## MCP Server (AI Agent Integration)

Add `cleaning-coordinator` to your MCP client configuration (Claude Desktop, Claude Code, T3 Code, OpenClaw, etc.):

```json
{
  "mcpServers": {
    "cleaning-coordinator": {
      "command": "uv",
      "args": ["run", "--directory", "/absolute/path/to/cleaning-coordinator", "python", "mcp_server.py"]
    }
  }
}
```

Set `CLEANING_DATA_DIR` if you want to store your CSVs and `config.json` outside the repository directory.

### Optional: SMS Automation via OpenMessage

If you use [OpenMessage](https://github.com/MaxGhenis/openmessage) for local SMS/RCS via Google Messages, start it with the included wrapper:

```bash
./openmessage_wrapper.sh
```

Environment variables supported by `openmessage_wrapper.sh`:
- `OPENMESSAGES_PORT` (default `7008`)
- `OPENMESSAGES_DATA_DIR` (default `$HOME/.local/share/openmessage`)
- `OPENMESSAGE_BIN` (default `openmessage`)

You can then preview or send directly from the CLI (or let your AI agent call OpenMessage's `send_message` MCP tool):
```bash
uv run python cleaning.py send 2026-12-TBD "Smith, John & Jane" --dry-run
uv run python cleaning.py send 2026-12-TBD "Smith, John & Jane"
```

---

## Running Tests

```bash
uv run python -m unittest test_cleaning.py -v
```

---

## Further Documentation

- **[INSTRUCTIONS.md](INSTRUCTIONS.md)** — Full CLI reference, CSV schema details, and coordinator workflow.
- **[agents.md](agents.md)** — Playbook and MCP tool reference for AI agents coordinating cleaning outreach.
- **[config.example.json](config.example.json)** — All configurable options and default scoring weights.

## License

[MIT](LICENSE)
