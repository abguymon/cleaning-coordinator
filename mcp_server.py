#!/usr/bin/env python3
"""
MCP (Model Context Protocol) server for Building Cleaning Coordinator.
Uses FastMCP from the MCP Python SDK to expose outreach and scheduling tools to AI agents.
"""

import csv
import json
import os

from mcp.server.fastmcp import FastMCP

import cleaning

mcp = FastMCP("cleaning-coordinator")


@mcp.tool()
def get_config() -> str:
    """Return the active coordinator configuration (building name, cleaning time, targets, salutation style, templates)."""
    cfg = cleaning.load_config()
    return json.dumps(cfg, indent=2)


@mcp.tool()
def init_tracker() -> str:
    """Sync cleaning_tracker.csv from the configured directory CSV while preserving exclusions, salutations, and contact preferences."""
    try:
        summary = cleaning.init_tracker()
    except Exception as e:
        return f"Error: {e}"

    lines = [
        f"Updated `{cleaning.TRACKER}` from `{summary['source_file']}` with **{summary['total']}** households:",
        f"- High priority: {summary['high']}",
        f"- Low priority: {summary['low']}",
        f"- Contactable (have a phone): {summary['contactable']}",
        f"- Excluded: {summary['excluded']}",
    ]
    if summary["preserved_exclusions"]:
        lines.append("\nPreserved exclusions:")
        for hh, reason in summary["preserved_exclusions"]:
            lines.append(f"- {hh}: {reason or '(no reason)'}")
    if summary["added"] or summary["removed"]:
        lines.append(
            f"\nDirectory changes: +{len(summary['added'])} added/renamed, "
            f"-{len(summary['removed'])} moved out/renamed"
        )
    if summary["no_phone_high_priority"]:
        lines.append("\nHigh-priority households with no phone on file:")
        for item in summary["no_phone_high_priority"]:
            emails = f" (email: {', '.join(item['emails'])})" if item["emails"] else ""
            lines.append(f"- {item['household']}{emails}")
    return "\n".join(lines)


@mcp.tool()
def create_cycle(year_month: str, force: bool = False) -> str:
    """Create a new monthly cleaning cycle CSV (e.g. '2026-12').

    Args:
        year_month: Month in YYYY-MM format.
        force: Set true only to overwrite an existing cycle file.
    """
    try:
        res = cleaning.create_cycle(year_month, force=force)
    except Exception as e:
        return f"Error: {e}"

    return (
        f"Created `{res['cycle_file']}`.\n"
        f"Saturdays in {res['year_month']}: {', '.join(res['saturdays'])}"
    )


@mcp.tool()
def get_cycle_status(
    saturday_date: str | None = None, cycle_month: str | None = None
) -> str:
    """Get an outreach status overview for all Saturdays in a cycle or details for a specific Saturday.

    Args:
        saturday_date: Optional Saturday date in YYYY-MM-DD format.
        cycle_month: Optional cycle month in YYYY-MM format (defaults to most recent cycle).
    """
    try:
        data = cleaning.get_status_data(
            saturday_date=saturday_date, cycle_month=cycle_month
        )
    except Exception as e:
        return f"Error: {e}"

    if data is None:
        return "No active cycle tracking files exist yet. Call `create_cycle` first."

    if saturday_date:
        text = f"### Status for {saturday_date} ({data['cycle_file']})\n\n"
        text += f"**Confirmed ({len(data['confirmed'])}):**\n"
        for r in data["confirmed"]:
            notes = f" — {r['Notes']}" if r.get("Notes") else ""
            text += f"- {r['Household']} ({r['Contact_Name']}){notes}\n"

        text += f"\n**Asked ({len(data['asked'])}):**\n"
        for r in data["asked"]:
            notes = f" — {r['Notes']}" if r.get("Notes") else ""
            text += f"- {r['Household']} ({r['Contact_Name']}) - asked {r['Date_Asked']}{notes}\n"

        if data.get("pending"):
            text += f"\n**Pending ({len(data['pending'])}):**\n"
            for r in data["pending"]:
                notes = f" — {r['Notes']}" if r.get("Notes") else ""
                text += f"- {r['Household']} ({r['Contact_Name']}){notes}\n"

        text += f"\n**Declined ({len(data['declined'])}):**\n"
        for r in data["declined"]:
            notes = f" ({r['Notes']})" if r.get("Notes") else ""
            text += f"- {r['Household']}{notes}\n"

        text += f"\n**No Response ({len(data['no_response'])}):**\n"
        for r in data["no_response"]:
            notes = f" ({r['Notes']})" if r.get("Notes") else ""
            text += f"- {r['Household']} - asked {r['Date_Asked']}{notes}\n"

        min_hh = data.get("min_households", 3)
        ideal_hh = data.get("ideal_households", 5)
        text += (
            f"\nTotal confirmed: {data['total_confirmed']} / {min_hh}-{ideal_hh} needed"
        )
        return text

    min_hh = data.get("min_households", 3)
    text = f"### Cycle Overview ({data['cycle_file']})\n\n"
    for sat in data["overview"]:
        parts = []
        if sat["confirmed"]:
            parts.append(f"confirmed: {sat['confirmed']}")
        if sat["asked"]:
            parts.append(f"asked: {sat['asked']}")
        if sat.get("pending"):
            parts.append(f"pending: {sat['pending']}")
        if sat["declined"]:
            parts.append(f"declined: {sat['declined']}")
        if sat["no_response"]:
            parts.append(f"no response: {sat['no_response']}")

        status_str = ", ".join(parts) if parts else "no outreach yet"
        fill = "✅" if sat["confirmed"] >= min_hh else "⏳"
        text += f"{fill} **{sat['saturday']}**: {status_str}\n"

    flex = data.get("flexible")
    if flex and flex["total"] > 0:
        fparts = []
        if flex["asked"]:
            fparts.append(f"asked: {flex['asked']}")
        if flex["pending"]:
            fparts.append(f"pending: {flex['pending']}")
        if flex["declined"]:
            fparts.append(f"declined: {flex['declined']}")
        if flex["no_response"]:
            fparts.append(f"no response: {flex['no_response']}")
        text += f"🗓️ **{flex['saturday']} (flexible)**: {', '.join(fparts)}\n"

    return text


@mcp.tool()
def get_suggestions(saturday_date: str, limit: int = 15) -> str:
    """Get ranked suggestions of households to contact for a specific Saturday date.

    Args:
        saturday_date: Saturday date in YYYY-MM-DD format.
        limit: Number of suggestions to return (default 15).
    """
    try:
        data = cleaning.get_suggestions_data(saturday_date)
    except Exception as e:
        return f"Error: {e}"

    text = f"### Suggestions for {saturday_date}\n"
    text += (
        f"Confirmed: {len(data['confirmed'])} | "
        f"Minimum still needed: {data['needed']} (ideal: {data['ideal_needed']})\n\n"
    )
    text += "Recommended households:\n"
    for i, item in enumerate(data["suggestions"][:limit], 1):
        flag_str = f" [{', '.join(item['flags'])}]" if item["flags"] else ""
        calling_str = f" | Callings: {item['callings']}" if item.get("callings") else ""
        text += (
            f"{i}. **{item['household']}** — {item['contact']} "
            f"({item['phone']} / `{item['mcp_phone']}`) | "
            f"Size: {item['household_size']} | Score: {item['score']}{flag_str}{calling_str}\n"
        )

    return text


@mcp.tool()
def compose_message(saturday_date: str, household: str) -> str:
    """Generate the contact phone number and tailored text message template for a household.

    Args:
        saturday_date: Saturday date in YYYY-MM-DD format.
        household: The household name (exact or unique partial match).
    """
    try:
        data = cleaning.compose_message_data(saturday_date, household)
    except Exception as e:
        return f"Error: {e}"

    warning = (
        f"WARNING: {data['household']} is EXCLUDED ({data['exclude_reason']})\n"
        if data["excluded"]
        else ""
    )
    return (
        f"{warning}"
        f"Household: {data['household']}\n"
        f"To: {data['contact']}\n"
        f"Phone: {data['phone']}\n"
        f"MCP Phone: {data['mcp_phone']}\n"
        f"Message: {data['message']}"
    )


@mcp.tool()
def record_outreach(saturday_date: str, household: str, notes: str = "") -> str:
    """Record that a household has been asked/contacted for a specific Saturday.

    Args:
        saturday_date: Saturday date in YYYY-MM-DD format.
        household: The household name (exact or unique partial match).
        notes: Optional notes.
    """
    try:
        row = cleaning.record_ask(saturday_date, household, notes=notes)
    except Exception as e:
        return f"Error: {e}"

    return (
        f"Recorded: {row['Household']} asked for {saturday_date}\n"
        f"Contact: {row['Contact_Name']} {row['Phone']}"
    )


@mcp.tool()
def update_status(
    saturday_date: str, household: str, status: str, notes: str | None = None
) -> str:
    """Update the response status (and optional notes) of a household for a Saturday.

    Args:
        saturday_date: Saturday date in YYYY-MM-DD format.
        household: The household name (exact or unique partial match).
        status: One of: pending, asked, confirmed, declined, no_response.
        notes: Optional note to store on the record (e.g. 'out of town, can help Dec 19').
    """
    try:
        row = cleaning.update_outreach_status(
            saturday_date, household, status, notes=notes
        )
    except Exception as e:
        return f"Error: {e}"

    note_str = f" (notes: {row['Notes']})" if row.get("Notes") else ""
    return f"Updated: {row['Household']} for {saturday_date} -> {status}{note_str}"


@mcp.tool()
def assign_saturday(
    from_date: str,
    household: str,
    to_saturday: str,
    status: str = "confirmed",
    notes: str | None = None,
) -> str:
    """Move a flexible monthly ask (e.g. '2026-12-TBD') to a specific Saturday once the household replies.

    Args:
        from_date: Original date or 'YYYY-MM-TBD' / 'TBD'.
        household: Household name (exact or unique partial match).
        to_saturday: Target Saturday in YYYY-MM-DD format.
        status: New status (defaults to 'confirmed').
        notes: Optional note.
    """
    try:
        row = cleaning.assign_saturday(
            from_date, household, to_saturday, status=status, notes=notes
        )
    except Exception as e:
        return f"Error: {e}"
    note_str = f" (notes: {row['Notes']})" if row.get("Notes") else ""
    return (
        f"Assigned: {row['Household']} -> {row['Saturday']} ({row['Status']}){note_str}"
    )


@mcp.tool()
def set_salutation(household: str, salutation: str = "") -> str:
    """Set or clear a custom salutation (e.g. 'Paul', 'Josh') for a household.

    Args:
        household: Household name (exact or unique partial match).
        salutation: Custom salutation text, or empty string to revert to auto Brother/Sister.
    """
    try:
        hh = cleaning.set_salutation(household, salutation=salutation)
    except Exception as e:
        return f"Error: {e}"
    if hh["Salutation"]:
        return f"Updated {hh['Household']}: Salutation='{hh['Salutation']}'"
    return f"Cleared custom salutation for {hh['Household']}."


@mcp.tool()
def record_attendance(saturday_date: str, household: str) -> str:
    """Record that a household actually showed up and helped clean on a Saturday (saves to historical record).

    Args:
        saturday_date: Saturday date in YYYY-MM-DD format.
        household: The household name (exact or unique partial match).
    """
    try:
        res = cleaning.record_attendance(saturday_date, household)
    except Exception as e:
        return f"Error: {e}"

    if res["already_logged"]:
        return f"Already in history: {res['household']} on {res['date']} (status ensured confirmed)."
    return f"Recorded in history: {res['household']} helped on {res['date']}."


@mcp.tool()
def exclude_household(household: str, reason: str = "") -> str:
    """Exclude a household from future recommendations with an optional reason.

    Args:
        household: The household name (exact or unique partial match).
        reason: Reason for exclusion.
    """
    try:
        hh = cleaning.set_exclude(household, exclude=True, reason=reason)
    except Exception as e:
        return f"Error: {e}"
    return f"Excluded: {hh['Household']} — {hh['Exclude_Reason'] or '(no reason)'}"


@mcp.tool()
def unexclude_household(household: str) -> str:
    """Re-enable a previously excluded household.

    Args:
        household: The household name (exact or unique partial match).
    """
    try:
        hh = cleaning.set_exclude(household, exclude=False)
    except Exception as e:
        return f"Error: {e}"
    return f"Re-enabled: {hh['Household']}"


@mcp.tool()
def set_prefer_secondary(household: str, prefer: bool = True) -> str:
    """Toggle whether to prefer texting the secondary contact for a household.

    Args:
        household: The household name (exact or unique partial match).
        prefer: True to prefer secondary contact, False for primary contact.
    """
    try:
        hh = cleaning.set_prefer_secondary(household, prefer=prefer)
    except Exception as e:
        return f"Error: {e}"
    contact, phone, _, _ = cleaning.get_preferred_contact(hh)
    return (
        f"Updated {hh['Household']}: Prefer_Secondary={hh['Prefer_Secondary']} "
        f"(active contact: {contact} {phone})"
    )


@mcp.tool()
def search_households(query: str = "") -> str:
    """Search or list households in cleaning_tracker.csv by name, contact, calling, or status.

    Args:
        query: Optional case-insensitive filter text.
    """
    try:
        tracker = cleaning.load_tracker()
    except Exception as e:
        return f"Error: {e}"

    if query.strip():
        q = query.strip().lower()
        tracker = [
            hh
            for hh in tracker
            if q in hh["Household"].lower()
            or q in hh.get("Primary_Contact", "").lower()
            or q in hh.get("Secondary_Contact", "").lower()
            or q in hh.get("Primary_Callings", "").lower()
            or q in hh.get("Secondary_Callings", "").lower()
            or (q == "excluded" and hh.get("Exclude") == "yes")
        ]

    if not tracker:
        return f"No households matched '{query}'."

    lines = [f"### Households ({len(tracker)} matched)\n"]
    for hh in tracker[:50]:
        contact, phone, _, _ = cleaning.get_preferred_contact(hh)
        excl = (
            f" [EXCLUDED: {hh['Exclude_Reason']}]" if hh.get("Exclude") == "yes" else ""
        )
        pref = " [prefer secondary]" if hh.get("Prefer_Secondary") == "yes" else ""
        lines.append(
            f"- **{hh['Household']}** [{hh['Priority']}] — {contact} "
            f"({phone or 'no phone'}) | Size: {hh['Household_Size']}{pref}{excl}"
        )
    if len(tracker) > 50:
        lines.append(
            f"\n...and {len(tracker) - 50} more. Narrow your query to see others."
        )
    return "\n".join(lines)


@mcp.tool()
def get_cleaning_history() -> str:
    """Return the historical log of households that helped clean."""
    history_path = cleaning.data_path(cleaning.HISTORY)
    if not os.path.exists(history_path):
        return "No cleaning history recorded yet."
    with open(history_path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        return "No cleaning history recorded yet."
    rows.sort(key=lambda r: r.get("Date", ""), reverse=True)
    lines = [f"### Cleaning History ({len(rows)} entries)\n"]
    for r in rows:
        lines.append(f"- **{r['Date']}** ({r['Cycle']}): {r['Household']}")
    return "\n".join(lines)


if __name__ == "__main__":
    mcp.run()
