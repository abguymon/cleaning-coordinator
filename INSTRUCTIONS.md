# Building Cleaning Coordinator — User Guide

## How It Works

The coordinator helps organize recurring volunteer building cleaning on a monthly schedule (e.g., 4–5 Saturdays per month, 3–5 households per date). Outreach is tracked at the **household** level — you message one adult contact per household and record confirmations, declines, notes, and attendance history.

## Data Files (All Gitignored)

| File | Purpose |
|------|---------|
| `config.json` | Optional local configuration (copied from `config.example.json`). |
| `directory.csv` (or `ward_directory.csv`) | Raw member directory export (one row per person). |
| `cleaning_tracker.csv` | Master household roster with contacts, priority, exclusions, custom salutations, and `Prefer_Secondary`. |
| `cleaning_history.csv` | Append-only, deduplicated log of who actually helped clean. |
| `cleaning_cycle_YYYY_MM.csv` | Per-month outreach log (`asked`, `confirmed`, `declined`, `no_response`, `pending`). |

## Directory CSV Schema

See [`directory.sample.csv`](directory.sample.csv). Both modern exports with `Role` (`Adult`/`Spouse`/`Child`) and legacy `First Name`/`Last Name` CSVs are supported:

- **Household**: `Household` (or `Family`, `Group`)
- **Names**: `Name` + `Household Last Name` (or `First Name` + `Last Name`)
- **Role** *(recommended when children are included)*: `Adult`, `Spouse`, `Child`. Children are counted in `Household_Size` and their youth roles can count toward activity, but they are never chosen as contacts.
- **Phone**: Normalized automatically to `+1XXXXXXXXXX` for SMS/MCP tools.
- **Priority / Roles**: `Roles` (or `Callings`, `Responsibilities`, `Active`). Households with at least one non-empty active role default to `high` priority.
- **Optional**: `Address`, `Email` (high-priority households with no phone are flagged during `init` along with any email on file).

## Coordinator Workflow

1. **Sync directory** (safe to re-run whenever members move in/out):
   ```bash
   python cleaning.py init
   ```
   Existing `Exclude`, `Exclude_Reason`, `Prefer_Secondary`, and `Salutation` values are automatically preserved.
2. **Create the monthly cycle**:
   ```bash
   python cleaning.py new-cycle 2026-12
   ```
3. **Choose your outreach style**:
   - **Flexible monthly batch**: Ask priority households which Saturday works (`YYYY-MM-TBD`), then move each household to their chosen date with `assign`:
     ```bash
     python cleaning.py compose 2026-12-TBD "Smith, John & Jane"
     python cleaning.py ask 2026-12-TBD "Smith, John & Jane"
     python cleaning.py assign 2026-12-TBD "Smith, John & Jane" 2026-12-12 confirmed
     ```
   - **Targeted date outreach**: Fill specific dates using ranked suggestions:
     ```bash
     python cleaning.py suggest 2026-12-05
     python cleaning.py compose 2026-12-05 "Brown, Mary"
     python cleaning.py ask 2026-12-05 "Brown, Mary"
     python cleaning.py update 2026-12-05 "Brown, Mary" confirmed --notes "Bringing vacuum"
     ```
4. **After each cleaning day**: Record actual attendance:
   ```bash
   python cleaning.py record 2026-12-05 "Brown, Mary"
   ```

## CLI Command Reference

```bash
python cleaning.py init
python cleaning.py new-cycle YYYY-MM [--force]
python cleaning.py suggest <YYYY-MM-DD> [--limit N]
python cleaning.py compose <date|YYYY-MM-TBD> <household>
python cleaning.py send <date|YYYY-MM-TBD> <household> [--dry-run] [--notes 'text']
python cleaning.py ask <date|YYYY-MM-TBD> <household> [--notes 'text']
python cleaning.py update <date|TBD> <household> <status> [--notes 'text']
python cleaning.py assign <from-date|TBD> <household> <to-date> [status] [--notes 'text']
python cleaning.py record <YYYY-MM-DD> <household>
python cleaning.py status [date|YYYY-MM-TBD]
python cleaning.py exclude <household> [--reason 'reason']
python cleaning.py unexclude <household>
python cleaning.py prefer-secondary <household> <yes|no>
python cleaning.py salutation <household> <text|--clear>
python cleaning.py households [search]
```

Valid statuses: `pending`, `asked`, `confirmed`, `declined`, `no_response`.

Household matching checks exact household name first, then unique partial match; ambiguous queries (e.g., multiple families with the same surname) return an error listing all matches.

## Ranking & Fairness

Default weights (all configurable under `scoring` in `config.json`):
- **High priority (has active roles)**: `+10`
- **Multi-person household (`size >= 2`)**: `+2`
- **Helped recently** (within `recent_history_days`, default 210 days): `-8` (older history: `-3`, plus repeat-helper cooldown)
- **Confirmed in a prior cycle** (even if attendance wasn't logged): `-6`
- **Asked in the immediately preceding cycle**: `-2`
- **Current cycle guardrails**:
  - Already `confirmed` for another date this month (or `declined` the whole month on `TBD`): **skipped**
  - Currently `asked` / `pending` on another date or `TBD`: `-12`
  - `no_response` earlier this month: `-4`
  - `declined` a specific earlier date: `-1`
- **Tie-breaking**: Deterministic per-cycle hash rotation ensures alphabetical order doesn't repeatedly burden the same households.
