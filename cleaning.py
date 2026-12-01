#!/usr/bin/env python3
"""Building Cleaning Coordinator — manages household outreach for volunteer cleaning."""

import asyncio
import calendar
import copy
import csv
import glob
import hashlib
import json
import os
import re
import sys
from collections import defaultdict
from datetime import date, datetime

# Default filenames (resolved inside get_data_dir())
CONFIG_FILE = "config.json"
WARD_DIR = "ward_directory.csv"
DEFAULT_DIR_FILE = "directory.csv"
TRACKER = "cleaning_tracker.csv"
HISTORY = "cleaning_history.csv"

VALID_STATUSES = ("pending", "asked", "confirmed", "declined", "no_response")
WEEKDAY_MAP = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}

DEFAULT_CONFIG = {
    "app_title": "Building Cleaning Coordinator",
    "app_subtitle": "Household outreach & volunteer scheduling",
    "building_name": "the building",
    "cleaning_time": "8:30am",
    "cleaning_day": "Saturday",
    "min_households": 3,
    "ideal_households": 5,
    "directory_file": "directory.csv",
    "salutation_style": "first_name",
    "group_phrase": "you and your family",
    "solo_phrase": "you",
    "message_template": (
        "Hey {salutation}, would {who} be able to come "
        "help clean {building_name} {when} at {cleaning_time}?"
    ),
    "flexible_message_template": (
        "Hey {salutation}, is there a {cleaning_day} this month that {who} "
        "could come help clean {building_name} at {cleaning_time}?"
    ),
    "priority_flag_label": "active roles",
    "dashboard_port": 7009,
    "openmessage_sse_url": "http://127.0.0.1:7008/mcp/sse",
    "extra_male_names": [],
    "extra_female_names": [],
    "scoring": {
        "priority_bonus": 10,
        "multi_person_bonus": 2,
        "recent_history_penalty": 8,
        "recent_history_days": 210,
        "older_history_penalty": 3,
        "prior_confirmed_penalty": 6,
        "prior_asked_penalty": 2,
        "active_ask_penalty": 12,
        "no_response_penalty": 4,
        "declined_other_day_penalty": 1,
    },
}

CYCLE_FIELDNAMES = [
    "Household",
    "Contact_Name",
    "Phone",
    "Saturday",
    "Status",
    "Date_Asked",
    "Notes",
]
TRACKER_FIELDNAMES = [
    "Household",
    "Primary_Contact",
    "Primary_Phone",
    "Primary_Callings",
    "Secondary_Contact",
    "Secondary_Phone",
    "Secondary_Callings",
    "Household_Size",
    "Has_Callings",
    "Address",
    "Priority",
    "Prefer_Secondary",
    "Salutation",
    "Exclude",
    "Exclude_Reason",
]
HISTORY_FIELDNAMES = ["Household", "Date", "Cycle"]


class AmbiguousHouseholdError(ValueError):
    """Raised when a partial household search matches multiple households."""

    def __init__(self, search, matches):
        self.search = search
        self.matches = matches
        names = "; ".join(matches)
        super().__init__(
            f"Ambiguous household '{search}'. Matches ({len(matches)}): {names}"
        )


# --- Paths & Config ---


def get_data_dir():
    """Return the directory where CSV data files and config.json live."""
    override = os.environ.get("CLEANING_DATA_DIR")
    if override:
        return os.path.abspath(override)
    return os.path.dirname(os.path.abspath(__file__))


def data_path(filename):
    """Resolve a filename inside the active data directory."""
    if os.path.isabs(filename):
        return filename
    return os.path.join(get_data_dir(), filename)


def load_config():
    """Load config.json merged over DEFAULT_CONFIG."""
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    cfg_path = data_path(CONFIG_FILE)
    if os.path.exists(cfg_path):
        with open(cfg_path, encoding="utf-8") as f:
            user_cfg = json.load(f)
        if isinstance(user_cfg, dict):
            for key, val in user_cfg.items():
                if key == "scoring" and isinstance(val, dict):
                    cfg["scoring"].update(val)
                else:
                    cfg[key] = val
    return cfg


def get_directory_path(cfg=None):
    """Resolve the input directory CSV path (config directory_file -> directory.csv -> ward_directory.csv)."""
    cfg = cfg or load_config()
    candidates = []
    configured = (cfg.get("directory_file") or "").strip()
    if configured:
        candidates.append(data_path(configured))
    for fallback in (DEFAULT_DIR_FILE, WARD_DIR):
        p = data_path(fallback)
        if p not in candidates:
            candidates.append(p)
    for path in candidates:
        if os.path.exists(path):
            return path
    return candidates[0]


def get_cycle_file(year_month=None):
    """Get full path to the cycle CSV. If year_month is omitted, find the most recent."""
    if year_month:
        return data_path(f"cleaning_cycle_{year_month.replace('-', '_')}.csv")
    pattern = data_path("cleaning_cycle_*.csv")
    files = sorted(glob.glob(pattern))
    return files[-1] if files else None


def get_all_cycle_files():
    """Return sorted list of full paths to all cycle CSV files."""
    return sorted(glob.glob(data_path("cleaning_cycle_*.csv")))


def parse_cycle_month_from_filename(cycle_file):
    """Extract YYYY-MM from cleaning_cycle_YYYY_MM.csv, or None."""
    base = os.path.basename(cycle_file)
    m = re.match(r"cleaning_cycle_(\d{4})_(\d{2})\.csv$", base)
    if not m:
        return None
    return f"{m.group(1)}-{m.group(2)}"


def get_target_days(year, month, day_name=None):
    """Get all dates matching the configured cleaning weekday in a month."""
    if day_name is None:
        day_name = load_config().get("cleaning_day", "Saturday")
    target_wd = WEEKDAY_MAP.get((day_name or "Saturday").strip().lower(), 5)
    cal = calendar.Calendar()
    return [
        f"{year}-{month:02d}-{day:02d}"
        for day, weekday in cal.itermonthdays2(year, month)
        if day != 0 and weekday == target_wd
    ]


def get_saturdays(year, month):
    """Get all Saturday dates in a given month as YYYY-MM-DD strings."""
    return get_target_days(year, month, "Saturday")


def is_flexible_date(date_str):
    """Return True if date_str represents an open-ended monthly ask (e.g. '2026-12-TBD')."""
    return bool(re.match(r"^\d{4}-\d{2}-TBD$", (date_str or "").strip(), re.IGNORECASE))


def resolve_target_date(date_str):
    """Normalize a concrete YYYY-MM-DD date or a flexible date ('TBD', 'YYYY-MM', 'YYYY-MM-TBD').

    Returns (normalized_date_str, cycle_month, is_flexible).
    """
    raw = (date_str or "").strip()
    if raw.upper() == "TBD":
        latest = get_cycle_file()
        ym = parse_cycle_month_from_filename(latest) if latest else None
        if not ym:
            raise FileNotFoundError("No active cycle file found for 'TBD'.")
        return f"{ym}-TBD", ym, True
    if re.match(r"^\d{4}-\d{2}$", raw):
        validate_year_month(raw)
        return f"{raw}-TBD", raw, True
    m = re.match(r"^(\d{4}-\d{2})-TBD$", raw, re.IGNORECASE)
    if m:
        ym = m.group(1)
        validate_year_month(ym)
        return f"{ym}-TBD", ym, True
    dt = validate_date(raw)
    ym = f"{dt.year:04d}-{dt.month:02d}"
    return raw, ym, False


def validate_date(date_str):
    """Validate YYYY-MM-DD date string and return a datetime.date."""
    try:
        return datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError as e:
        raise ValueError(
            f"Invalid date '{date_str}'. Expected YYYY-MM-DD format."
        ) from e


def validate_year_month(year_month):
    """Validate YYYY-MM string and return (year, month)."""
    if not re.match(r"^\d{4}-\d{2}$", year_month):
        raise ValueError(
            f"Invalid cycle month '{year_month}'. Expected YYYY-MM format (e.g. 2026-12)."
        )
    year, month = map(int, year_month.split("-"))
    if not (1 <= month <= 12):
        raise ValueError(f"Invalid month '{month}' in '{year_month}'.")
    return year, month


def normalize_phone(phone):
    """Convert (555) 010-1234 to +15550101234 for SMS/MCP texting."""
    digits = "".join(c for c in (phone or "") if c.isdigit())
    if len(digits) == 10:
        return f"+1{digits}"
    if len(digits) == 11 and digits[0] == "1":
        return f"+{digits}"
    return (phone or "").strip()


def _format_day_no_pad(dt):
    """Cross-platform formatting like 'December 5'."""
    return f"{dt.strftime('%B')} {dt.day}"


# --- Gender, Name & Salutation Helpers ---

MALE_NAMES = {
    "aaron",
    "adam",
    "adrian",
    "alan",
    "albert",
    "alex",
    "alexander",
    "allan",
    "allen",
    "andrew",
    "anthony",
    "arthur",
    "austin",
    "ben",
    "benjamin",
    "bill",
    "blake",
    "bob",
    "brad",
    "bradley",
    "brandon",
    "brett",
    "brian",
    "brooks",
    "bruce",
    "bryan",
    "bryce",
    "caleb",
    "cameron",
    "carl",
    "carlos",
    "carter",
    "chad",
    "charles",
    "charlie",
    "chris",
    "christian",
    "christopher",
    "chuck",
    "cody",
    "cole",
    "colin",
    "connor",
    "conner",
    "craig",
    "curtis",
    "dale",
    "dan",
    "daniel",
    "danny",
    "david",
    "dean",
    "dennis",
    "derek",
    "don",
    "donald",
    "doug",
    "douglas",
    "drew",
    "dylan",
    "ed",
    "eddie",
    "edward",
    "eli",
    "elijah",
    "elliot",
    "eric",
    "erik",
    "ethan",
    "evan",
    "frank",
    "fred",
    "gabriel",
    "garrett",
    "gary",
    "gavin",
    "george",
    "glen",
    "glenn",
    "gordon",
    "graham",
    "grant",
    "greg",
    "gregory",
    "guy",
    "harold",
    "harrison",
    "harry",
    "hayden",
    "henry",
    "howard",
    "hunter",
    "ian",
    "isaac",
    "isaiah",
    "jack",
    "jackson",
    "jacob",
    "jake",
    "james",
    "jared",
    "jason",
    "jay",
    "jeff",
    "jeffrey",
    "jeremy",
    "jerry",
    "jesse",
    "jim",
    "jimmy",
    "joe",
    "joel",
    "john",
    "johnathan",
    "jon",
    "jonathan",
    "jordan",
    "jose",
    "joseph",
    "josh",
    "joshua",
    "justin",
    "kaleb",
    "keith",
    "ken",
    "kenneth",
    "kevin",
    "kyle",
    "lance",
    "larry",
    "lawrence",
    "leo",
    "levi",
    "liam",
    "logan",
    "louis",
    "lucas",
    "luke",
    "lyle",
    "marcus",
    "mark",
    "martin",
    "mason",
    "matt",
    "matthew",
    "max",
    "michael",
    "mike",
    "miles",
    "mitchell",
    "nathan",
    "nathaniel",
    "neil",
    "nicholas",
    "nick",
    "noah",
    "nolan",
    "oliver",
    "oscar",
    "owen",
    "patrick",
    "paul",
    "peter",
    "phil",
    "philip",
    "phillip",
    "porter",
    "randall",
    "randy",
    "ray",
    "raymond",
    "richard",
    "rick",
    "riley",
    "rob",
    "robert",
    "roger",
    "ron",
    "ronald",
    "rory",
    "ross",
    "roy",
    "russell",
    "ryan",
    "sam",
    "samuel",
    "scott",
    "sean",
    "seth",
    "shane",
    "shawn",
    "sid",
    "simon",
    "spencer",
    "stacy",
    "stan",
    "stanley",
    "stephen",
    "steve",
    "steven",
    "stuart",
    "tanner",
    "terry",
    "theodore",
    "thomas",
    "tim",
    "timothy",
    "todd",
    "tom",
    "tony",
    "travis",
    "trevor",
    "troy",
    "tyler",
    "vern",
    "victor",
    "vincent",
    "walter",
    "warren",
    "wayne",
    "wesley",
    "will",
    "william",
    "wyatt",
    "xander",
    "xavier",
    "zach",
    "zachary",
}

FEMALE_NAMES = {
    "abigail",
    "alexis",
    "alice",
    "alison",
    "allison",
    "alyssa",
    "amanda",
    "amber",
    "amelia",
    "amy",
    "ana",
    "andrea",
    "angela",
    "ann",
    "anna",
    "anne",
    "ashley",
    "aspen",
    "audrey",
    "aurora",
    "ava",
    "barbara",
    "becky",
    "beth",
    "betty",
    "beverly",
    "bonnie",
    "brenda",
    "brittany",
    "brooke",
    "caitlin",
    "camille",
    "carol",
    "caroline",
    "carolyn",
    "carrie",
    "catherine",
    "cathy",
    "charlotte",
    "chelsea",
    "cheryl",
    "chloe",
    "christina",
    "christine",
    "cindy",
    "claire",
    "clara",
    "colleen",
    "connie",
    "courtney",
    "crystal",
    "cynthia",
    "dana",
    "danielle",
    "darlene",
    "dawn",
    "debbie",
    "deborah",
    "debra",
    "denise",
    "diana",
    "diane",
    "donna",
    "dorothy",
    "eleanor",
    "elena",
    "elizabeth",
    "ella",
    "ellen",
    "ellie",
    "emily",
    "emma",
    "erica",
    "erin",
    "eva",
    "evelyn",
    "faith",
    "fawn",
    "fiona",
    "frances",
    "gail",
    "gale",
    "gloria",
    "grace",
    "gwen",
    "hailey",
    "hannah",
    "harmony",
    "haylie",
    "heather",
    "heidi",
    "helen",
    "hollie",
    "holly",
    "hope",
    "irene",
    "isabella",
    "jackie",
    "jacqueline",
    "jada",
    "jamie",
    "jane",
    "janet",
    "janice",
    "jean",
    "jeanne",
    "jen",
    "jennifer",
    "jenny",
    "jessica",
    "jill",
    "joan",
    "joanna",
    "jocelyn",
    "jodi",
    "joy",
    "joyce",
    "judith",
    "judy",
    "julia",
    "julie",
    "june",
    "kaitlyn",
    "karen",
    "karla",
    "katelyn",
    "katherine",
    "kathleen",
    "kathryn",
    "kathy",
    "katie",
    "kay",
    "kayla",
    "kelly",
    "kendra",
    "kenzie",
    "kim",
    "kimberly",
    "kirsten",
    "kristen",
    "kristin",
    "kristina",
    "kylee",
    "lacey",
    "laura",
    "lauren",
    "leah",
    "leslie",
    "lillian",
    "lily",
    "linda",
    "lindsay",
    "lisa",
    "lori",
    "louise",
    "lucy",
    "lydia",
    "lyndsay",
    "lynn",
    "madeline",
    "madison",
    "maggie",
    "marcy",
    "margaret",
    "maria",
    "marie",
    "marilyn",
    "marisa",
    "marjorie",
    "marla",
    "martha",
    "mary",
    "megan",
    "melanie",
    "melinda",
    "melissa",
    "michelle",
    "molly",
    "monica",
    "morgan",
    "nancy",
    "naomi",
    "natalie",
    "nicole",
    "nina",
    "nora",
    "olivia",
    "paige",
    "pam",
    "pamela",
    "pat",
    "patricia",
    "paula",
    "peggy",
    "penny",
    "phoebe",
    "phyllis",
    "rachel",
    "rebecca",
    "rebekah",
    "regina",
    "renae",
    "renee",
    "rhonda",
    "rita",
    "robin",
    "rosa",
    "rose",
    "ruby",
    "ruth",
    "samantha",
    "sandra",
    "sara",
    "sarah",
    "savannah",
    "shannon",
    "sharon",
    "sheila",
    "shelby",
    "shelli",
    "shelly",
    "sheryl",
    "shirley",
    "sierra",
    "simone",
    "sofia",
    "sophia",
    "stacey",
    "stacie",
    "stacy",
    "stella",
    "stephanie",
    "sue",
    "summer",
    "susan",
    "suzanne",
    "sylvia",
    "tamara",
    "tammy",
    "tanya",
    "tara",
    "taylor",
    "teresa",
    "terri",
    "tessa",
    "theresa",
    "tiffany",
    "tina",
    "tish",
    "tonya",
    "tracy",
    "tricia",
    "valerie",
    "vanessa",
    "veronica",
    "vicki",
    "vicky",
    "victoria",
    "violet",
    "virginia",
    "vivian",
    "wanda",
    "wendy",
    "whitney",
    "yvonne",
    "zoe",
}

UNISEX_NAMES = {
    "alex",
    "aspen",
    "casey",
    "jamie",
    "jordan",
    "kelly",
    "leslie",
    "logan",
    "morgan",
    "riley",
    "robin",
    "sam",
    "stacy",
    "taylor",
}


def detect_gender(first_name, roles="", role="", is_couple=False, cfg=None):
    """Detect gender from role context, couple position, and first name."""
    tokens = (first_name or "").strip().split()
    name = tokens[0].lower() if tokens else ""

    roles_lower = (roles or "").lower()
    if any(
        h in roles_lower
        for h in (
            "elders quorum",
            "elder",
            "priests quorum",
            "priest",
            "teachers quorum",
            "deacons quorum",
            "deacon",
            "bishop",
            "high council",
            "stake president",
            "stake young men",
            "aaronic priesthood",
            "ward clerk",
            "ward assistant clerk",
            "executive secretary",
        )
    ):
        return "male"
    if any(
        h in roles_lower
        for h in (
            "relief society",
            "rs activity",
            "young women",
            "nursery music",
            "primary president",
            "primary first counselor",
            "primary second counselor",
            "primary secretary",
        )
    ):
        return "female"

    role_lower = (role or "").strip().lower()
    if is_couple and name in UNISEX_NAMES:
        if role_lower == "adult":
            return "male"
        if role_lower == "spouse":
            return "female"

    extra_male = {n.strip().lower() for n in (cfg or {}).get("extra_male_names", [])}
    extra_female = {
        n.strip().lower() for n in (cfg or {}).get("extra_female_names", [])
    }

    if name in extra_male or name in MALE_NAMES:
        return "male"
    if name in extra_female or name in FEMALE_NAMES:
        return "female"

    if is_couple:
        if role_lower == "adult":
            return "male"
        if role_lower == "spouse":
            return "female"

    return "unknown"


def get_salutation(
    contact_name,
    household_name,
    callings="",
    role="",
    is_couple=False,
    style=None,
    cfg=None,
):
    """Derive salutation according to configured salutation_style.

    Styles:
      - 'first_name' (generic default): e.g. 'John'
      - 'brother_sister': e.g. 'Brother Smith' / 'Sister Smith' (falls back to first name)
      - 'mr_ms': e.g. 'Mr. Smith' / 'Ms. Smith' (falls back to first name)
      - 'full_name': e.g. 'John Smith'
    """
    cfg = cfg or load_config()
    active_style = (
        (style or cfg.get("salutation_style") or "first_name").strip().lower()
    )

    first_name = contact_name.strip().split()[0] if contact_name.strip() else ""
    last_name = household_name.split(",")[0].strip()

    if active_style == "first_name":
        return first_name or last_name
    if active_style == "full_name":
        return contact_name.strip() or last_name

    if not is_couple and "&" in household_name:
        is_couple = True
    if is_couple and not role and "," in household_name:
        names_part = household_name.split(",", 1)[1]
        amp_parts = names_part.split("&")
        if len(amp_parts) == 2:
            left_first = (
                amp_parts[0].strip().split()[0].lower() if amp_parts[0].strip() else ""
            )
            right_first = (
                amp_parts[1].strip().split()[0].lower() if amp_parts[1].strip() else ""
            )
            if first_name.lower() == left_first:
                role = "Adult"
            elif first_name.lower() == right_first:
                role = "Spouse"

    gender = detect_gender(
        first_name, roles=callings, role=role, is_couple=is_couple, cfg=cfg
    )

    if active_style == "mr_ms":
        if gender == "male":
            return f"Mr. {last_name}"
        if gender == "female":
            return f"Ms. {last_name}"
        return first_name or last_name

    # Default titled style: brother_sister
    if gender == "male":
        return f"Brother {last_name}"
    if gender == "female":
        return f"Sister {last_name}"
    return first_name or last_name


def _row_household(row):
    for col in ("Household", "Family", "Group"):
        if col in row and row[col].strip():
            return row[col].strip()
    return ""


def _row_roles(row):
    for col in ("Callings", "Roles", "Responsibilities", "Active"):
        if col in row and row[col].strip():
            return row[col].strip()
    return ""


def _member_given_name(member):
    if "First Name" in member:
        return member.get("First Name", "").strip()
    return member.get("Name", "").strip()


def _member_last_name(member, household_name):
    for col in ("Last Name", "Household Last Name"):
        if col in member and member.get(col, "").strip():
            return member[col].strip()
    return household_name.split(",")[0].strip()


def format_contact_name(member, household_name):
    """Build a clean full contact name without duplicating surnames."""
    given = _member_given_name(member)
    last_name = _member_last_name(member, household_name)

    if not given:
        return last_name
    if not last_name:
        return given

    if "First Name" in member:
        if (
            given.lower().endswith(f" {last_name.lower()}")
            or given.lower() == last_name.lower()
        ):
            return given
        return f"{given} {last_name}".strip()

    given_words = given.split()
    last_words = last_name.split()
    if len(given_words) >= len(last_words) and [
        w.lower() for w in given_words[-len(last_words) :]
    ] == [w.lower() for w in last_words]:
        return given

    hh_given_tokens = set()
    if "," in household_name:
        after_comma = household_name.split(",", 1)[1]
        for tok in re.split(r"[\s&]+", after_comma.strip()):
            if tok:
                hh_given_tokens.add(tok.lower())
    if len(given_words) >= 3 and given_words[-1].lower() not in hh_given_tokens:
        return given

    return f"{given} {last_name}".strip()


# --- Tracker & Lookup Helpers ---


def load_tracker():
    """Load the cleaning tracker CSV as a list of dicts."""
    tracker_path = data_path(TRACKER)
    if not os.path.exists(tracker_path):
        raise FileNotFoundError(
            f"{TRACKER} not found in {get_data_dir()}. Run: python cleaning.py init"
        )
    with open(tracker_path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def save_tracker(rows):
    """Write rows back to cleaning_tracker.csv."""
    tracker_path = data_path(TRACKER)
    normalized = [{k: row.get(k, "") for k in TRACKER_FIELDNAMES} for row in rows]
    with open(tracker_path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=TRACKER_FIELDNAMES)
        writer.writeheader()
        writer.writerows(normalized)


def find_household(tracker_rows, search):
    """Find a household by exact match first, then unique partial match.

    Raises AmbiguousHouseholdError if multiple households match.
    Returns None if no household matches.
    """
    search_clean = search.strip()
    if not search_clean:
        return None
    search_lower = search_clean.lower()

    for row in tracker_rows:
        if row["Household"].strip().lower() == search_lower:
            return row

    hh_matches = [
        row for row in tracker_rows if search_lower in row["Household"].lower()
    ]
    if len(hh_matches) == 1:
        return hh_matches[0]
    if len(hh_matches) > 1:
        raise AmbiguousHouseholdError(
            search_clean, [r["Household"] for r in hh_matches]
        )

    contact_matches = [
        row
        for row in tracker_rows
        if search_lower in row.get("Primary_Contact", "").lower()
        or search_lower in row.get("Secondary_Contact", "").lower()
    ]
    if len(contact_matches) == 1:
        return contact_matches[0]
    if len(contact_matches) > 1:
        raise AmbiguousHouseholdError(
            search_clean, [r["Household"] for r in contact_matches]
        )

    return None


def get_preferred_contact(hh):
    """Return (contact_name, phone, roles, role_type) respecting Prefer_Secondary."""
    is_couple = bool(hh.get("Secondary_Contact", "").strip()) or "&" in hh["Household"]
    if hh.get("Prefer_Secondary") == "yes" and hh.get("Secondary_Phone", "").strip():
        return (
            hh["Secondary_Contact"],
            hh["Secondary_Phone"],
            hh.get("Secondary_Callings", ""),
            "Spouse" if is_couple else "Adult",
        )
    if hh.get("Primary_Phone", "").strip():
        return (
            hh["Primary_Contact"],
            hh["Primary_Phone"],
            hh.get("Primary_Callings", ""),
            "Adult",
        )
    if hh.get("Secondary_Phone", "").strip():
        return (
            hh["Secondary_Contact"],
            hh["Secondary_Phone"],
            hh.get("Secondary_Callings", ""),
            "Spouse" if is_couple else "Adult",
        )
    return (
        hh["Primary_Contact"],
        "",
        hh.get("Primary_Callings", ""),
        "Adult",
    )


def _select_primary_secondary(hh_name, adults, cfg=None):
    """Select (primary, secondary) adult contacts for a household."""
    if not adults:
        return None, None
    if len(adults) == 1:
        return adults[0], None

    role_adult = next(
        (m for m in adults if m.get("Role", "").strip().lower() == "adult"), None
    )
    role_spouse = next(
        (m for m in adults if m.get("Role", "").strip().lower() == "spouse"), None
    )
    if role_adult and role_spouse:
        primary, secondary = role_adult, role_spouse
    else:
        parts = hh_name.split(",", 1)
        if len(parts) > 1 and "&" in parts[1]:
            amp_parts = parts[1].strip().split("&")
            first_hint = (
                amp_parts[0].strip().split()[0].lower() if amp_parts[0].strip() else ""
            )
            second_hint = (
                amp_parts[1].strip().split()[0].lower()
                if len(amp_parts) > 1 and amp_parts[1].strip()
                else ""
            )
        else:
            first_hint, second_hint = "", ""

        primary, secondary = None, None
        for m in adults:
            given = _member_given_name(m)
            fname = given.split()[0].lower() if given else ""
            if first_hint and fname == first_hint and not primary:
                primary = m
            elif second_hint and fname == second_hint and not secondary:
                secondary = m

        if not primary or not secondary:
            for m in adults:
                if m is primary or m is secondary:
                    continue
                gender = detect_gender(_member_given_name(m), _row_roles(m), cfg=cfg)
                if gender == "male" and not primary:
                    primary = m
                elif not secondary:
                    secondary = m

        if not primary:
            primary = adults[0]
        if not secondary:
            secondary = next((m for m in adults if m is not primary), None)

    if (
        secondary
        and not primary.get("Phone", "").strip()
        and secondary.get("Phone", "").strip()
    ):
        primary, secondary = secondary, primary

    return primary, secondary


# --- Core Operations ---


def init_tracker():
    """Generate/sync cleaning_tracker.csv from directory CSV while preserving manual overrides."""
    cfg = load_config()
    dir_path = get_directory_path(cfg)
    if not os.path.exists(dir_path):
        raise FileNotFoundError(
            f"Directory CSV not found (checked {os.path.basename(dir_path)}, "
            f"{DEFAULT_DIR_FILE}, {WARD_DIR} in {get_data_dir()}). "
            "Copy directory.sample.csv or export your directory CSV first."
        )

    existing_by_hh = {}
    existing_by_phone = {}
    tracker_path = data_path(TRACKER)
    if os.path.exists(tracker_path):
        with open(tracker_path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                hh_key = row["Household"].strip()
                existing_by_hh[hh_key] = row
                for phone_col in ("Primary_Phone", "Secondary_Phone"):
                    norm = normalize_phone(row.get(phone_col, ""))
                    if norm and norm.startswith("+"):
                        existing_by_phone[norm] = row

    with open(dir_path, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))

    if not rows:
        raise ValueError(f"{os.path.basename(dir_path)} is empty.")

    households = defaultdict(list)
    for row in rows:
        hh_name = _row_household(row)
        if hh_name:
            households[hh_name].append(row)

    tracker_rows = []
    preserved_exclusions = []
    preserved_preferences = []
    no_phone_high = []

    for hh_name, members in households.items():
        adults = [m for m in members if m.get("Role", "").strip().lower() != "child"]
        if not adults:
            adults = members

        primary, secondary = _select_primary_secondary(hh_name, adults, cfg=cfg)

        all_roles = [_row_roles(m) for m in members]
        has_roles = any(
            r and r.lower() not in ("no", "false", "0", "none") for r in all_roles
        )

        primary_phone = primary.get("Phone", "").strip() if primary else ""
        secondary_phone = secondary.get("Phone", "").strip() if secondary else ""

        prev = existing_by_hh.get(hh_name)
        if not prev:
            for p in (primary_phone, secondary_phone):
                norm = normalize_phone(p)
                if norm in existing_by_phone:
                    cand = existing_by_phone[norm]
                    if (
                        cand["Household"].split(",")[0].strip().lower()
                        == hh_name.split(",")[0].strip().lower()
                    ):
                        prev = cand
                        break

        prefer_secondary = (
            prev.get("Prefer_Secondary", "no").strip() if prev else "no"
        ) or "no"
        salutation_override = prev.get("Salutation", "").strip() if prev else ""
        exclude = prev.get("Exclude", "").strip() if prev else ""
        exclude_reason = prev.get("Exclude_Reason", "").strip() if prev else ""

        if exclude == "yes":
            preserved_exclusions.append((hh_name, exclude_reason))
        if prefer_secondary == "yes":
            preserved_preferences.append(hh_name)

        if has_roles and not primary_phone and not secondary_phone:
            emails = [
                m.get("Email", "").strip() for m in adults if m.get("Email", "").strip()
            ]
            no_phone_high.append({"household": hh_name, "emails": emails})

        tracker_rows.append(
            {
                "Household": hh_name,
                "Primary_Contact": format_contact_name(primary, hh_name)
                if primary
                else "",
                "Primary_Phone": primary_phone,
                "Primary_Callings": _row_roles(primary) if primary else "",
                "Secondary_Contact": format_contact_name(secondary, hh_name)
                if secondary
                else "",
                "Secondary_Phone": secondary_phone,
                "Secondary_Callings": _row_roles(secondary) if secondary else "",
                "Household_Size": str(len(members)),
                "Has_Callings": "yes" if has_roles else "no",
                "Address": (primary or members[0]).get("Address", "").strip(),
                "Priority": "high" if has_roles else "low",
                "Prefer_Secondary": prefer_secondary,
                "Salutation": salutation_override,
                "Exclude": exclude,
                "Exclude_Reason": exclude_reason,
            }
        )

    tracker_rows.sort(
        key=lambda r: (0 if r["Priority"] == "high" else 1, r["Household"].lower())
    )
    save_tracker(tracker_rows)

    new_hh_set = set(households.keys())
    old_hh_set = set(existing_by_hh.keys())
    added = sorted(new_hh_set - old_hh_set) if existing_by_hh else []
    removed = sorted(old_hh_set - new_hh_set) if existing_by_hh else []

    high = sum(1 for r in tracker_rows if r["Priority"] == "high")
    low = sum(1 for r in tracker_rows if r["Priority"] == "low")
    contactable = sum(
        1 for r in tracker_rows if r["Primary_Phone"] or r["Secondary_Phone"]
    )
    excluded_count = sum(1 for r in tracker_rows if r["Exclude"] == "yes")

    return {
        "source_file": os.path.basename(dir_path),
        "total": len(tracker_rows),
        "high": high,
        "low": low,
        "contactable": contactable,
        "excluded": excluded_count,
        "added": added,
        "removed": removed,
        "preserved_exclusions": preserved_exclusions,
        "preserved_preferences": preserved_preferences,
        "no_phone_high_priority": no_phone_high,
    }


def cmd_init():
    """CLI wrapper for init_tracker."""
    try:
        summary = init_tracker()
    except (FileNotFoundError, ValueError) as e:
        print(f"Error: {e}")
        return

    print(
        f"Updated {TRACKER} from {summary['source_file']} with {summary['total']} households"
    )
    print(f"  High priority: {summary['high']}")
    print(f"  Low priority: {summary['low']}")
    print(f"  Contactable (have a phone): {summary['contactable']}")
    if summary["preserved_exclusions"]:
        print(f"  Preserved exclusions: {len(summary['preserved_exclusions'])}")
        for hh, reason in summary["preserved_exclusions"]:
            print(f"    - {hh}: {reason or '(no reason)'}")
    if summary["added"] or summary["removed"]:
        print(
            f"  Directory diff: +{len(summary['added'])} added/renamed, "
            f"-{len(summary['removed'])} moved out/renamed"
        )
    if summary["no_phone_high_priority"]:
        print(
            f"  Note: {len(summary['no_phone_high_priority'])} high-priority households have no phone:"
        )
        for item in summary["no_phone_high_priority"]:
            email_str = (
                f" (email: {', '.join(item['emails'])})" if item["emails"] else ""
            )
            print(f"    - {item['household']}{email_str}")


def create_cycle(year_month, force=False):
    """Create a new cycle CSV for a given YYYY-MM."""
    cfg = load_config()
    year, month = validate_year_month(year_month)
    target_days = get_target_days(year, month, cfg.get("cleaning_day"))
    filename = get_cycle_file(year_month)

    if os.path.exists(filename) and not force:
        raise FileExistsError(
            f"Cycle file {os.path.basename(filename)} already exists. "
            "Pass force=True (or --force) to overwrite."
        )

    with open(filename, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CYCLE_FIELDNAMES)
        writer.writeheader()

    return {
        "cycle_file": os.path.basename(filename),
        "path": filename,
        "year_month": year_month,
        "saturdays": target_days,
    }


def cmd_new_cycle(year_month, force=False):
    """CLI wrapper for create_cycle."""
    cfg = load_config()
    try:
        res = create_cycle(year_month, force=force)
    except (ValueError, FileExistsError) as e:
        print(f"Error: {e}")
        return
    day_label = f"{cfg.get('cleaning_day', 'Saturday')}s"
    print(f"Created {res['cycle_file']}")
    print(f"{day_label} in {res['year_month']}: {', '.join(res['saturdays'])}")


def _load_history_stats():
    stats = {}
    history_path = data_path(HISTORY)
    if not os.path.exists(history_path):
        return stats
    with open(history_path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            hh = row.get("Household", "").strip()
            dt = row.get("Date", "").strip()
            cyc = row.get("Cycle", "").strip()
            if not hh:
                continue
            entry = stats.setdefault(
                hh, {"count": 0, "last_date": "", "last_cycle": ""}
            )
            entry["count"] += 1
            if dt > entry["last_date"]:
                entry["last_date"] = dt
                entry["last_cycle"] = cyc
    return stats


def _load_prior_cycle_stats(current_cycle_file):
    current_base = os.path.basename(current_cycle_file)
    prior_files = [
        p for p in get_all_cycle_files() if os.path.basename(p) < current_base
    ]
    most_recent_prior = prior_files[-1] if prior_files else None

    confirmed_prior = {}
    asked_prior_count = defaultdict(int)
    asked_most_recent_prior = set()

    for path in prior_files:
        is_latest_prior = path == most_recent_prior
        with open(path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                hh = row.get("Household", "").strip()
                status = row.get("Status", "").strip()
                sat = row.get("Saturday", "").strip()
                if not hh:
                    continue
                asked_prior_count[hh] += 1
                if is_latest_prior:
                    asked_most_recent_prior.add(hh)
                if status == "confirmed" and sat > confirmed_prior.get(hh, ""):
                    confirmed_prior[hh] = sat

    return confirmed_prior, asked_prior_count, asked_most_recent_prior


def _cycle_rotation_key(household_name, cycle_month):
    return hashlib.sha256(f"{cycle_month}:{household_name}".encode()).hexdigest()


def get_suggestions_data(saturday_date):
    """Retrieve ranked suggestions and status metadata for a target date."""
    cfg = load_config()
    scoring = cfg["scoring"]
    min_hh = int(cfg.get("min_households", 3))
    ideal_hh = int(cfg.get("ideal_households", 5))
    prio_label = cfg.get("priority_flag_label", "active roles")

    sat_dt = validate_date(saturday_date)
    cycle_month = f"{sat_dt.year:04d}-{sat_dt.month:02d}"
    cycle_file = get_cycle_file(cycle_month)

    if not cycle_file or not os.path.exists(cycle_file):
        raise FileNotFoundError(
            f"No cycle file for {cycle_month}. Run: python cleaning.py new-cycle {cycle_month}"
        )

    tracker = load_tracker()

    with open(cycle_file, encoding="utf-8-sig", newline="") as f:
        cycle_rows = list(csv.DictReader(f))

    history_stats = _load_history_stats()
    confirmed_prior, asked_prior_count, asked_most_recent_prior = (
        _load_prior_cycle_stats(cycle_file)
    )

    asked_this_saturday = set()
    confirmed_this_saturday = []
    confirmed_this_cycle = set()
    active_ask_this_cycle = set()
    declined_month = set()
    declined_this_cycle = {}
    no_response_this_cycle = {}

    for row in cycle_rows:
        hh = row.get("Household", "").strip()
        sat = row.get("Saturday", "").strip()
        status = row.get("Status", "").strip()
        if sat == saturday_date:
            asked_this_saturday.add(hh)
            if status == "confirmed":
                confirmed_this_saturday.append(hh)
        else:
            if status == "confirmed":
                confirmed_this_cycle.add(hh)
            elif status in ("asked", "pending"):
                active_ask_this_cycle.add(hh)
            elif status == "declined":
                if is_flexible_date(sat):
                    declined_month.add(hh)
                else:
                    declined_this_cycle[hh] = sat
            elif status == "no_response":
                no_response_this_cycle[hh] = sat

    candidates = []
    for hh in tracker:
        name = hh["Household"]

        if hh.get("Exclude") == "yes":
            continue
        if (
            not hh.get("Primary_Phone", "").strip()
            and not hh.get("Secondary_Phone", "").strip()
        ):
            continue
        if name in asked_this_saturday:
            continue
        if name in confirmed_this_cycle or name in declined_month:
            continue

        score = 0
        flags = []

        if hh.get("Priority") == "high":
            score += scoring["priority_bonus"]
            flags.append(prio_label)

        try:
            hh_size = int(hh.get("Household_Size") or "1")
        except ValueError:
            hh_size = 1
        if hh_size >= 2:
            score += scoring["multi_person_bonus"]

        hist = history_stats.get(name)
        last_helped = ""
        times_helped = 0
        recent_days = scoring["recent_history_days"]
        if hist:
            last_helped = hist["last_date"]
            times_helped = hist["count"]
            try:
                days_since = (sat_dt - validate_date(last_helped)).days
            except ValueError:
                days_since = 999
            if days_since <= recent_days:
                score -= scoring["recent_history_penalty"]
            else:
                score -= scoring["older_history_penalty"]
            if times_helped > 1:
                score -= min(4, (times_helped - 1) * 2)
            flags.append(f"helped {last_helped}")
        elif name in confirmed_prior:
            last_conf = confirmed_prior[name]
            try:
                days_since = (sat_dt - validate_date(last_conf)).days
            except ValueError:
                days_since = 999
            score -= (
                scoring["prior_confirmed_penalty"] if days_since <= recent_days else 2
            )
            flags.append(f"confirmed {last_conf}")

        if name in asked_most_recent_prior and not hist and name not in confirmed_prior:
            score -= scoring["prior_asked_penalty"]
            flags.append("asked last cycle")

        if name in active_ask_this_cycle:
            score -= scoring["active_ask_penalty"]
            flags.append("awaiting reply this cycle")
        elif name in no_response_this_cycle:
            score -= scoring["no_response_penalty"]
            flags.append(f"no response {no_response_this_cycle[name]}")
        elif name in declined_this_cycle:
            score -= scoring["declined_other_day_penalty"]
            flags.append(f"declined {declined_this_cycle[name]}")

        sort_key = (
            -score,
            times_helped,
            asked_prior_count.get(name, 0),
            _cycle_rotation_key(name, cycle_month),
        )
        candidates.append((sort_key, score, flags, last_helped, hh))

    candidates.sort(key=lambda x: x[0])

    results = []
    for _, score, flags, last_helped, hh in candidates:
        contact, phone, roles, _ = get_preferred_contact(hh)
        results.append(
            {
                "household": hh["Household"],
                "contact": contact,
                "phone": phone,
                "mcp_phone": normalize_phone(phone),
                "callings": roles,
                "roles": roles,
                "household_size": int(hh.get("Household_Size") or "1"),
                "score": score,
                "flags": flags,
                "last_helped": last_helped,
                "details": hh,
            }
        )

    return {
        "saturday_date": saturday_date,
        "confirmed": confirmed_this_saturday,
        "needed": max(0, min_hh - len(confirmed_this_saturday)),
        "ideal_needed": max(0, ideal_hh - len(confirmed_this_saturday)),
        "min_households": min_hh,
        "ideal_households": ideal_hh,
        "suggestions": results,
    }


def cmd_suggest(saturday_date, limit=15):
    """Suggest households to ask for a date."""
    try:
        data = get_suggestions_data(saturday_date)
    except (FileNotFoundError, ValueError) as e:
        print(f"Error: {e}")
        return

    print(f"\n=== Suggestions for {saturday_date} ===")
    print(f"Currently confirmed: {len(data['confirmed'])}")
    print(
        f"Still need: {data['needed']} households "
        f"(minimum {data['min_households']}, ideally {data['ideal_households']})"
    )
    print("\nTop suggestions (recommend asking ~8-10):\n")

    for i, item in enumerate(data["suggestions"][:limit], 1):
        flag_str = f"  [{', '.join(item['flags'])}]" if item["flags"] else ""
        print(
            f"  {i:2d}. {item['household']} — {item['contact']} {item['phone']} "
            f"(size: {item['household_size']}, score: {item['score']}){flag_str}"
        )


def compose_message_data(saturday_date, household_search, today=None):
    """Build composed SMS data for a household and date (or flexible 'YYYY-MM-TBD')."""
    cfg = load_config()
    target_date, _, flexible = resolve_target_date(saturday_date)
    tracker = load_tracker()
    hh = find_household(tracker, household_search)
    if not hh:
        raise KeyError(f"Household '{household_search}' not found in tracker")

    contact, phone, roles, role = get_preferred_contact(hh)
    if not phone:
        raise ValueError(f"Household '{hh['Household']}' has no phone number on file")

    is_couple = bool(hh.get("Secondary_Contact", "").strip()) or "&" in hh["Household"]
    custom_sal = (hh.get("Salutation") or "").strip()
    salutation = custom_sal or get_salutation(
        contact,
        hh["Household"],
        callings=roles,
        role=role,
        is_couple=is_couple,
        cfg=cfg,
    )

    try:
        hh_size = int(hh.get("Household_Size") or "1")
    except ValueError:
        hh_size = 1
    who_phrase = (
        cfg.get("group_phrase", "you and your family")
        if (hh_size >= 2 or is_couple)
        else cfg.get("solo_phrase", "you")
    )

    cleaning_day = cfg.get("cleaning_day", "Saturday")
    building_name = cfg.get("building_name", "the building")
    cleaning_time = cfg.get("cleaning_time", "8:30am")

    if flexible:
        template = cfg.get(
            "flexible_message_template", DEFAULT_CONFIG["flexible_message_template"]
        )
        message = template.format(
            salutation=salutation,
            who=who_phrase,
            building_name=building_name,
            cleaning_time=cleaning_time,
            cleaning_day=cleaning_day,
            when="this month",
            date_display="this month",
        )
    else:
        sat_dt = validate_date(target_date)
        date_display = _format_day_no_pad(sat_dt)
        day_name = sat_dt.strftime("%A")
        ref_today = today or date.today()
        delta_days = (sat_dt - ref_today).days
        if 0 <= delta_days <= 7:
            when_phrase = f"this {day_name} ({date_display})"
        elif 8 <= delta_days <= 13:
            when_phrase = f"next {day_name} ({date_display})"
        else:
            when_phrase = f"on {day_name}, {date_display}"

        template = cfg.get("message_template", DEFAULT_CONFIG["message_template"])
        message = template.format(
            salutation=salutation,
            who=who_phrase,
            building_name=building_name,
            cleaning_time=cleaning_time,
            cleaning_day=day_name,
            when=when_phrase,
            date_display=date_display,
        )

    return {
        "household": hh["Household"],
        "contact": contact,
        "phone": phone,
        "mcp_phone": normalize_phone(phone),
        "salutation": salutation,
        "saturday_date": target_date,
        "message": message,
        "excluded": hh.get("Exclude") == "yes",
        "exclude_reason": hh.get("Exclude_Reason", ""),
    }


def cmd_compose(saturday_date, household_search):
    """Show the composed message for a household (for review before sending)."""
    try:
        data = compose_message_data(saturday_date, household_search)
    except (FileNotFoundError, KeyError, ValueError) as e:
        print(f"Error: {e}")
        return

    if data["excluded"]:
        print(f"WARNING: {data['household']} is EXCLUDED ({data['exclude_reason']})")
    print(f"Household: {data['household']}")
    print(f"To: {data['contact']}")
    print(f"Phone: {data['phone']}")
    print(f"MCP Phone: {data['mcp_phone']}")
    print(f"Message: {data['message']}")


async def _send_via_openmessage_async(phone, message, sse_url):
    from mcp import ClientSession
    from mcp.client.sse import sse_client

    async with (
        sse_client(sse_url) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        res = await session.call_tool(
            "send_message",
            {"recipient": phone, "platform": "sms", "message": message},
        )
        text = " ".join(getattr(c, "text", str(c)) for c in res.content)
        if res.isError:
            raise RuntimeError(f"OpenMessage error: {text}")
        return text


def send_sms_outreach(saturday_date, household_search, notes="", dry_run=False):
    """Compose, optionally send via OpenMessage MCP SSE, and log outreach."""
    cfg = load_config()
    data = compose_message_data(saturday_date, household_search)
    if data["excluded"]:
        raise ValueError(
            f"Household '{data['household']}' is excluded ({data['exclude_reason'] or 'no reason'})."
        )
    if dry_run:
        return {"dry_run": True, **data}

    sse_url = cfg.get("openmessage_sse_url", "http://127.0.0.1:7008/mcp/sse")
    result_text = asyncio.run(
        _send_via_openmessage_async(data["mcp_phone"], data["message"], sse_url)
    )
    row = record_ask(data["saturday_date"], data["household"], notes=notes)
    return {"dry_run": False, "send_result": result_text, "record": row, **data}


def cmd_send(saturday_date, household_search, notes="", dry_run=False):
    """CLI wrapper for send_sms_outreach."""
    try:
        res = send_sms_outreach(
            saturday_date, household_search, notes=notes, dry_run=dry_run
        )
    except Exception as e:
        print(f"Error: {e}")
        return
    if res["dry_run"]:
        print("[DRY RUN] Would send:")
        print(f"  To: {res['contact']} ({res['mcp_phone']})")
        print(f"  Date: {res['saturday_date']}")
        print(f"  Message: {res['message']}")
    else:
        print(f"Sent: {res['send_result']}")
        print(f"Logged: {res['household']} -> {res['saturday_date']} (asked)")


def record_ask(saturday_date, household_search, notes="", allow_excluded=False):
    """Record that a household was asked for a date (or flexible 'YYYY-MM-TBD')."""
    target_date, cycle_month, _ = resolve_target_date(saturday_date)
    cycle_file = get_cycle_file(cycle_month)

    if not cycle_file or not os.path.exists(cycle_file):
        raise FileNotFoundError(
            f"No cycle file for {cycle_month}. Run: python cleaning.py new-cycle {cycle_month}"
        )

    tracker = load_tracker()
    hh = find_household(tracker, household_search)
    if not hh:
        raise KeyError(f"Household '{household_search}' not found in tracker")

    if hh.get("Exclude") == "yes" and not allow_excluded:
        raise ValueError(
            f"Household '{hh['Household']}' is excluded ({hh.get('Exclude_Reason') or 'no reason'}). "
            "Unexclude first if you intend to contact them."
        )

    contact_name, phone, _, _ = get_preferred_contact(hh)
    if not phone:
        raise ValueError(f"Household '{hh['Household']}' has no phone number on file")

    with open(cycle_file, encoding="utf-8-sig", newline="") as f:
        existing_rows = list(csv.DictReader(f))
    for row in existing_rows:
        if row["Household"] == hh["Household"] and row["Saturday"] == target_date:
            raise ValueError(
                f"Household '{hh['Household']}' is already recorded for {target_date} "
                f"(status: {row['Status']}). Use update to change status."
            )

    new_row = {
        "Household": hh["Household"],
        "Contact_Name": contact_name,
        "Phone": phone,
        "Saturday": target_date,
        "Status": "asked",
        "Date_Asked": datetime.now().strftime("%Y-%m-%d"),
        "Notes": notes.strip(),
    }

    with open(cycle_file, "a", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CYCLE_FIELDNAMES)
        writer.writerow(new_row)

    return new_row


def cmd_ask(saturday_date, household_search, notes=""):
    """CLI wrapper for record_ask."""
    try:
        row = record_ask(saturday_date, household_search, notes=notes)
    except (FileNotFoundError, KeyError, ValueError) as e:
        print(f"Error: {e}")
        return
    print(f"Recorded: {row['Household']} asked for {row['Saturday']}")
    print(f"  Contact: {row['Contact_Name']} {row['Phone']}")


def update_outreach_status(saturday_date, household_search, status, notes=None):
    """Update the status (and optionally notes) of a household for a date or flexible TBD."""
    target_date, cycle_month, _ = resolve_target_date(saturday_date)
    cycle_file = get_cycle_file(cycle_month)

    if not cycle_file or not os.path.exists(cycle_file):
        raise FileNotFoundError(f"No cycle file for {cycle_month}")

    if status not in VALID_STATUSES:
        raise ValueError(
            f"Invalid status '{status}'. Must be one of: {', '.join(VALID_STATUSES)}"
        )

    with open(cycle_file, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames or CYCLE_FIELDNAMES
        rows = list(reader)

    search_lower = household_search.strip().lower()
    sat_rows = [r for r in rows if r["Saturday"] == target_date]

    exact = [r for r in sat_rows if r["Household"].strip().lower() == search_lower]
    if exact:
        target = exact[0]
    else:
        partial = [r for r in sat_rows if search_lower in r["Household"].lower()]
        if len(partial) == 1:
            target = partial[0]
        elif len(partial) > 1:
            raise AmbiguousHouseholdError(
                household_search, [r["Household"] for r in partial]
            )
        else:
            raise KeyError(f"No record found for '{household_search}' on {target_date}")

    target["Status"] = status
    if notes is not None:
        target["Notes"] = notes.strip()

    with open(cycle_file, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    return target


def cmd_update(saturday_date, household_search, status, notes=None):
    """CLI wrapper for update_outreach_status."""
    try:
        row = update_outreach_status(
            saturday_date, household_search, status, notes=notes
        )
    except (FileNotFoundError, KeyError, ValueError) as e:
        print(f"Error: {e}")
        return
    note_str = f" (notes: {row['Notes']})" if row.get("Notes") else ""
    print(f"Updated: {row['Household']} for {row['Saturday']} -> {status}{note_str}")


def assign_saturday(
    from_date, household_search, to_saturday, status="confirmed", notes=None
):
    """Move an outreach record (e.g. from YYYY-MM-TBD) to a specific date and update its status."""
    src_date, src_month, _ = resolve_target_date(from_date)
    dst_dt = validate_date(to_saturday)
    dst_month = f"{dst_dt.year:04d}-{dst_dt.month:02d}"
    if src_month != dst_month:
        raise ValueError(
            f"Cannot move record across cycles ({src_month} -> {dst_month})."
        )
    if status not in VALID_STATUSES:
        raise ValueError(
            f"Invalid status '{status}'. Must be one of: {', '.join(VALID_STATUSES)}"
        )

    cycle_file = get_cycle_file(src_month)
    if not cycle_file or not os.path.exists(cycle_file):
        raise FileNotFoundError(f"No cycle file for {src_month}")

    with open(cycle_file, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames or CYCLE_FIELDNAMES
        rows = list(reader)

    search_lower = household_search.strip().lower()
    src_rows = [r for r in rows if r["Saturday"] == src_date]
    exact = [r for r in src_rows if r["Household"].strip().lower() == search_lower]
    if exact:
        target = exact[0]
    else:
        partial = [r for r in src_rows if search_lower in r["Household"].lower()]
        if len(partial) == 1:
            target = partial[0]
        elif len(partial) > 1:
            raise AmbiguousHouseholdError(
                household_search, [r["Household"] for r in partial]
            )
        else:
            raise KeyError(f"No record found for '{household_search}' on {src_date}")

    for r in rows:
        if (
            r is not target
            and r["Household"] == target["Household"]
            and r["Saturday"] == to_saturday
        ):
            raise ValueError(
                f"Household '{target['Household']}' already has a record on {to_saturday}."
            )

    target["Saturday"] = to_saturday
    target["Status"] = status
    if notes is not None:
        target["Notes"] = notes.strip()

    with open(cycle_file, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    return target


def cmd_assign(
    from_date, household_search, to_saturday, status="confirmed", notes=None
):
    """CLI wrapper for assign_saturday."""
    try:
        row = assign_saturday(
            from_date, household_search, to_saturday, status=status, notes=notes
        )
    except (FileNotFoundError, KeyError, ValueError) as e:
        print(f"Error: {e}")
        return
    note_str = f" (notes: {row['Notes']})" if row.get("Notes") else ""
    print(
        f"Assigned: {row['Household']} -> {row['Saturday']} ({row['Status']}){note_str}"
    )


def record_attendance(saturday_date, household_search):
    """Record that a household actually came to help (deduplicated)."""
    sat_dt = validate_date(saturday_date)
    cycle = f"{sat_dt.year:04d}-{sat_dt.month:02d}"

    tracker = load_tracker()
    hh = find_household(tracker, household_search)
    if not hh:
        raise KeyError(f"Household '{household_search}' not found in tracker")

    full_name = hh["Household"]
    history_path = data_path(HISTORY)
    file_exists = os.path.exists(history_path)

    already_logged = False
    if file_exists:
        with open(history_path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                if row["Household"] == full_name and row["Date"] == saturday_date:
                    already_logged = True
                    break

    if not already_logged:
        with open(history_path, "a", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=HISTORY_FIELDNAMES)
            if not file_exists:
                writer.writeheader()
            writer.writerow(
                {
                    "Household": full_name,
                    "Date": saturday_date,
                    "Cycle": cycle,
                }
            )

    cycle_updated = False
    cycle_file = get_cycle_file(cycle)
    if cycle_file and os.path.exists(cycle_file):
        try:
            update_outreach_status(saturday_date, full_name, "confirmed")
            cycle_updated = True
        except KeyError:
            contact_name, phone, _, _ = get_preferred_contact(hh)
            with open(cycle_file, "a", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=CYCLE_FIELDNAMES)
                writer.writerow(
                    {
                        "Household": full_name,
                        "Contact_Name": contact_name,
                        "Phone": phone,
                        "Saturday": saturday_date,
                        "Status": "confirmed",
                        "Date_Asked": saturday_date,
                        "Notes": "walk-in / recorded attendance",
                    }
                )
            cycle_updated = True

    return {
        "household": full_name,
        "date": saturday_date,
        "cycle": cycle,
        "already_logged": already_logged,
        "cycle_updated": cycle_updated,
    }


def cmd_record(saturday_date, household_search):
    """CLI wrapper for record_attendance."""
    try:
        res = record_attendance(saturday_date, household_search)
    except (FileNotFoundError, KeyError, ValueError) as e:
        print(f"Error: {e}")
        return
    if res["already_logged"]:
        print(f"Already in history: {res['household']} on {res['date']}")
    else:
        print(f"Recorded in history: {res['household']} helped on {res['date']}")
    if res["cycle_updated"]:
        print(f"Cycle status ensured: {res['household']} -> confirmed")


def set_exclude(household_search, exclude=True, reason=""):
    """Exclude or unexclude a household in cleaning_tracker.csv."""
    rows = load_tracker()
    hh = find_household(rows, household_search)
    if not hh:
        raise KeyError(f"Household '{household_search}' not found in tracker")

    if exclude:
        hh["Exclude"] = "yes"
        hh["Exclude_Reason"] = reason.strip()
    else:
        hh["Exclude"] = ""
        hh["Exclude_Reason"] = ""

    save_tracker(rows)
    return hh


def cmd_exclude(household_search, reason=""):
    try:
        hh = set_exclude(household_search, exclude=True, reason=reason)
    except (FileNotFoundError, KeyError, ValueError) as e:
        print(f"Error: {e}")
        return
    print(f"Excluded: {hh['Household']} — {hh['Exclude_Reason'] or '(no reason)'}")


def cmd_unexclude(household_search):
    try:
        hh = set_exclude(household_search, exclude=False)
    except (FileNotFoundError, KeyError, ValueError) as e:
        print(f"Error: {e}")
        return
    print(f"Re-enabled: {hh['Household']}")


def set_prefer_secondary(household_search, prefer=True):
    """Set Prefer_Secondary ('yes' or 'no') for a household."""
    rows = load_tracker()
    hh = find_household(rows, household_search)
    if not hh:
        raise KeyError(f"Household '{household_search}' not found in tracker")

    if prefer and not hh.get("Secondary_Phone", "").strip():
        raise ValueError(
            f"Household '{hh['Household']}' has no secondary phone number on file."
        )

    hh["Prefer_Secondary"] = "yes" if prefer else "no"
    save_tracker(rows)
    return hh


def cmd_prefer_secondary(household_search, value):
    val_lower = value.strip().lower()
    if val_lower not in ("yes", "no"):
        print("Error: Value must be 'yes' or 'no'")
        return
    try:
        hh = set_prefer_secondary(household_search, prefer=(val_lower == "yes"))
    except (FileNotFoundError, KeyError, ValueError) as e:
        print(f"Error: {e}")
        return
    contact, phone, _, _ = get_preferred_contact(hh)
    print(
        f"Updated {hh['Household']}: Prefer_Secondary={hh['Prefer_Secondary']} "
        f"(active contact: {contact} {phone})"
    )


def set_salutation(household_search, salutation=""):
    """Set or clear a custom salutation override for a household."""
    rows = load_tracker()
    hh = find_household(rows, household_search)
    if not hh:
        raise KeyError(f"Household '{household_search}' not found in tracker")

    hh["Salutation"] = salutation.strip()
    save_tracker(rows)
    return hh


def cmd_salutation(household_search, salutation=""):
    try:
        hh = set_salutation(household_search, salutation=salutation)
    except (FileNotFoundError, KeyError, ValueError) as e:
        print(f"Error: {e}")
        return
    if hh["Salutation"]:
        print(f"Updated {hh['Household']}: Salutation='{hh['Salutation']}'")
    else:
        print(f"Cleared custom salutation for {hh['Household']}")


def get_status_data(saturday_date=None, cycle_month=None):
    """Retrieve status data for a specific date (or flexible TBD) or the full cycle."""
    cfg = load_config()
    resolved_date = None
    if saturday_date:
        resolved_date, cycle_month, _ = resolve_target_date(saturday_date)

    cycle_file = get_cycle_file(cycle_month)
    if not cycle_file or not os.path.exists(cycle_file):
        return None

    with open(cycle_file, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))

    cycle_base = os.path.basename(cycle_file)
    parsed_month = parse_cycle_month_from_filename(cycle_file)

    if resolved_date:
        sat_rows = [r for r in rows if r["Saturday"] == resolved_date]
        confirmed = [r for r in sat_rows if r["Status"] == "confirmed"]
        asked = [r for r in sat_rows if r["Status"] == "asked"]
        pending = [r for r in sat_rows if r["Status"] == "pending"]
        declined = [r for r in sat_rows if r["Status"] == "declined"]
        no_response = [r for r in sat_rows if r["Status"] == "no_response"]

        return {
            "cycle_file": cycle_base,
            "cycle_month": parsed_month,
            "empty": len(sat_rows) == 0,
            "saturday_date": resolved_date,
            "confirmed": confirmed,
            "asked": asked,
            "pending": pending,
            "declined": declined,
            "no_response": no_response,
            "total_confirmed": len(confirmed),
            "min_households": int(cfg.get("min_households", 3)),
            "ideal_households": int(cfg.get("ideal_households", 5)),
        }

    sat_set = {
        r["Saturday"]
        for r in rows
        if r.get("Saturday") and not is_flexible_date(r["Saturday"])
    }
    if parsed_month:
        y, m = map(int, parsed_month.split("-"))
        sat_set.update(get_target_days(y, m, cfg.get("cleaning_day")))
    saturdays = sorted(sat_set)

    overview = []
    for sat in saturdays:
        sat_rows = [r for r in rows if r["Saturday"] == sat]
        overview.append(
            {
                "saturday": sat,
                "confirmed": sum(1 for r in sat_rows if r["Status"] == "confirmed"),
                "asked": sum(1 for r in sat_rows if r["Status"] == "asked"),
                "pending": sum(1 for r in sat_rows if r["Status"] == "pending"),
                "declined": sum(1 for r in sat_rows if r["Status"] == "declined"),
                "no_response": sum(1 for r in sat_rows if r["Status"] == "no_response"),
            }
        )

    flex_key = f"{parsed_month}-TBD" if parsed_month else "TBD"
    flex_rows = [r for r in rows if is_flexible_date(r.get("Saturday", ""))]
    flexible = {
        "saturday": flex_key,
        "total": len(flex_rows),
        "asked": sum(1 for r in flex_rows if r["Status"] == "asked"),
        "pending": sum(1 for r in flex_rows if r["Status"] == "pending"),
        "declined": sum(1 for r in flex_rows if r["Status"] == "declined"),
        "no_response": sum(1 for r in flex_rows if r["Status"] == "no_response"),
    }

    return {
        "cycle_file": cycle_base,
        "cycle_month": parsed_month,
        "empty": len(rows) == 0,
        "saturdays": saturdays,
        "overview": overview,
        "flexible": flexible,
        "min_households": int(cfg.get("min_households", 3)),
        "ideal_households": int(cfg.get("ideal_households", 5)),
    }


def cmd_status(saturday_date=None):
    """Show status for a date or the full cycle."""
    try:
        data = get_status_data(saturday_date)
    except ValueError as e:
        print(f"Error: {e}")
        return

    if data is None:
        print("No cycle file found.")
        return

    min_hh = data.get("min_households", 3)
    ideal_hh = data.get("ideal_households", 5)

    if saturday_date:
        confirmed = data["confirmed"]
        asked = data["asked"]
        pending = data["pending"]
        declined = data["declined"]
        no_response = data["no_response"]

        print(f"\n=== Status for {data['saturday_date']} ({data['cycle_file']}) ===\n")

        print(f"Confirmed ({len(confirmed)}):")
        for r in confirmed:
            notes = f" — {r['Notes']}" if r.get("Notes") else ""
            print(f"  + {r['Household']} — {r['Contact_Name']}{notes}")

        if asked:
            print(f"\nAsked, awaiting response ({len(asked)}):")
            for r in asked:
                notes = f" — {r['Notes']}" if r.get("Notes") else ""
                print(
                    f"  ? {r['Household']} — {r['Contact_Name']} (asked {r['Date_Asked']}){notes}"
                )

        if pending:
            print(f"\nPending ({len(pending)}):")
            for r in pending:
                notes = f" — {r['Notes']}" if r.get("Notes") else ""
                print(f"  ~ {r['Household']} — {r['Contact_Name']}{notes}")

        if declined:
            print(f"\nDeclined ({len(declined)}):")
            for r in declined:
                notes = f" — {r['Notes']}" if r.get("Notes") else ""
                print(f"  x {r['Household']}{notes}")

        if no_response:
            print(f"\nNo response ({len(no_response)}):")
            for r in no_response:
                notes = f" — {r['Notes']}" if r.get("Notes") else ""
                print(f"  . {r['Household']} (asked {r['Date_Asked']}){notes}")

        print(
            f"\nTotal confirmed: {data['total_confirmed']} / {min_hh}-{ideal_hh} needed"
        )
    else:
        print(f"\n=== Cycle Overview ({data['cycle_file']}) ===\n")
        for sat in data["overview"]:
            parts = []
            if sat["confirmed"]:
                parts.append(f"confirmed: {sat['confirmed']}")
            if sat["asked"]:
                parts.append(f"asked: {sat['asked']}")
            if sat["pending"]:
                parts.append(f"pending: {sat['pending']}")
            if sat["declined"]:
                parts.append(f"declined: {sat['declined']}")
            if sat["no_response"]:
                parts.append(f"no response: {sat['no_response']}")

            status_str = ", ".join(parts) if parts else "no outreach yet"
            fill = "+" if sat["confirmed"] >= min_hh else "."
            print(f"  {fill} {sat['saturday']}: {status_str}")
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
            print(f"  ~ {flex['saturday']} (flexible): {', '.join(fparts)}")


def cmd_households(search=None):
    """List households in the tracker (optionally filtered by search)."""
    try:
        tracker = load_tracker()
    except FileNotFoundError as e:
        print(f"Error: {e}")
        return

    if search:
        q = search.lower()
        tracker = [
            hh
            for hh in tracker
            if q in hh["Household"].lower()
            or q in hh.get("Primary_Contact", "").lower()
            or q in hh.get("Secondary_Contact", "").lower()
            or q in hh.get("Primary_Callings", "").lower()
            or q in hh.get("Secondary_Callings", "").lower()
        ]

    print(f"\n=== Households ({len(tracker)}) ===\n")
    for hh in tracker:
        contact, phone, _, _ = get_preferred_contact(hh)
        phone_disp = phone or "(no phone)"
        priority = hh["Priority"]
        excl = (
            f" [EXCLUDED: {hh['Exclude_Reason']}]" if hh.get("Exclude") == "yes" else ""
        )
        pref = " [prefer secondary]" if hh.get("Prefer_Secondary") == "yes" else ""
        sal = f" [salutation: {hh['Salutation']}]" if hh.get("Salutation") else ""
        print(
            f"  [{priority:4s}] {hh['Household']} — {contact} {phone_disp} "
            f"(size: {hh['Household_Size']}){pref}{sal}{excl}"
        )


def _extract_flag(args, flag_name):
    if flag_name in args:
        idx = args.index(flag_name)
        return args[:idx], " ".join(args[idx + 1 :])
    return args, None


def usage():
    print(
        """
Building Cleaning Coordinator

Usage:
  python cleaning.py init                                                   Sync cleaning_tracker.csv from directory CSV (preserves exclusions/prefs)
  python cleaning.py new-cycle YYYY-MM [--force]                            Create a new monthly cycle CSV
  python cleaning.py suggest <YYYY-MM-DD> [--limit N]                       Suggest households to ask
  python cleaning.py compose <date|YYYY-MM-TBD> <household>                 Preview the text message
  python cleaning.py send <date|YYYY-MM-TBD> <household> [--dry-run]        Send via OpenMessage MCP and log ask
  python cleaning.py ask <date|YYYY-MM-TBD> <household> [--notes 'text']    Record a household was asked
  python cleaning.py update <date|TBD> <household> <status> [--notes 'txt'] Update status (and optional notes)
  python cleaning.py assign <from-date> <household> <to-date> [status]      Move flexible ask to a concrete date
  python cleaning.py record <YYYY-MM-DD> <household>                        Record a household helped (history)
  python cleaning.py status [date|YYYY-MM-TBD]                              Show cycle or date status
  python cleaning.py exclude <household> [--reason 'reason']                Exclude from future suggestions
  python cleaning.py unexclude <household>                                  Remove exclusion
  python cleaning.py prefer-secondary <household> <yes|no>                  Prefer texting secondary contact
  python cleaning.py salutation <household> <text|--clear>                  Set custom salutation (e.g. first name)
  python cleaning.py households [search]                                    List or search households

Statuses: pending, asked, confirmed, declined, no_response
"""
    )


def main():
    if len(sys.argv) < 2:
        usage()
        sys.exit(1)

    cmd = sys.argv[1]

    if cmd == "init":
        cmd_init()
    elif cmd == "new-cycle":
        if len(sys.argv) < 3:
            print("Usage: python cleaning.py new-cycle YYYY-MM [--force]")
            sys.exit(1)
        cmd_new_cycle(sys.argv[2], force=("--force" in sys.argv[3:]))
    elif cmd == "suggest":
        if len(sys.argv) < 3:
            print("Usage: python cleaning.py suggest <YYYY-MM-DD> [--limit N]")
            sys.exit(1)
        limit = 15
        if "--limit" in sys.argv[3:]:
            idx = sys.argv.index("--limit")
            if idx + 1 < len(sys.argv):
                limit = int(sys.argv[idx + 1])
        cmd_suggest(sys.argv[2], limit=limit)
    elif cmd == "compose":
        if len(sys.argv) < 4:
            print("Usage: python cleaning.py compose <date|YYYY-MM-TBD> <household>")
            sys.exit(1)
        cmd_compose(sys.argv[2], " ".join(sys.argv[3:]))
    elif cmd == "send":
        if len(sys.argv) < 4:
            print(
                "Usage: python cleaning.py send <date|YYYY-MM-TBD> <household> [--dry-run] [--notes 'text']"
            )
            sys.exit(1)
        raw_args = [a for a in sys.argv[3:] if a != "--dry-run"]
        dry_run = "--dry-run" in sys.argv[3:]
        rest, notes = _extract_flag(raw_args, "--notes")
        cmd_send(sys.argv[2], " ".join(rest), notes=notes or "", dry_run=dry_run)
    elif cmd == "ask":
        if len(sys.argv) < 4:
            print(
                "Usage: python cleaning.py ask <date|YYYY-MM-TBD> <household> [--notes 'text']"
            )
            sys.exit(1)
        rest, notes = _extract_flag(sys.argv[3:], "--notes")
        cmd_ask(sys.argv[2], " ".join(rest), notes=notes or "")
    elif cmd == "update":
        if len(sys.argv) < 5:
            print(
                "Usage: python cleaning.py update <date|TBD> <household> <status> [--notes 'text']"
            )
            sys.exit(1)
        rest, notes = _extract_flag(sys.argv[3:], "--notes")
        if len(rest) < 2:
            print(
                "Usage: python cleaning.py update <date|TBD> <household> <status> [--notes 'text']"
            )
            sys.exit(1)
        cmd_update(sys.argv[2], " ".join(rest[:-1]), rest[-1], notes=notes)
    elif cmd == "assign":
        if len(sys.argv) < 5:
            print(
                "Usage: python cleaning.py assign <from-date|TBD> <household> <to-date> [status] [--notes 'text']"
            )
            sys.exit(1)
        rest, notes = _extract_flag(sys.argv[3:], "--notes")
        status = "confirmed"
        if rest and rest[-1] in VALID_STATUSES:
            status = rest[-1]
            rest = rest[:-1]
        if len(rest) < 2:
            print(
                "Usage: python cleaning.py assign <from-date|TBD> <household> <to-date> [status] [--notes 'text']"
            )
            sys.exit(1)
        cmd_assign(
            sys.argv[2], " ".join(rest[:-1]), rest[-1], status=status, notes=notes
        )
    elif cmd == "record":
        if len(sys.argv) < 4:
            print("Usage: python cleaning.py record <YYYY-MM-DD> <household>")
            sys.exit(1)
        cmd_record(sys.argv[2], " ".join(sys.argv[3:]))
    elif cmd == "status":
        cmd_status(sys.argv[2] if len(sys.argv) >= 3 else None)
    elif cmd == "exclude":
        if len(sys.argv) < 3:
            print(
                "Usage: python cleaning.py exclude <household> [--reason 'reason text']"
            )
            sys.exit(1)
        rest, reason = _extract_flag(sys.argv[2:], "--reason")
        cmd_exclude(" ".join(rest), reason or "")
    elif cmd == "unexclude":
        if len(sys.argv) < 3:
            print("Usage: python cleaning.py unexclude <household>")
            sys.exit(1)
        cmd_unexclude(" ".join(sys.argv[2:]))
    elif cmd == "prefer-secondary":
        if len(sys.argv) < 4:
            print("Usage: python cleaning.py prefer-secondary <household> <yes|no>")
            sys.exit(1)
        cmd_prefer_secondary(" ".join(sys.argv[2:-1]), sys.argv[-1])
    elif cmd == "salutation":
        if len(sys.argv) < 4:
            print("Usage: python cleaning.py salutation <household> <text|--clear>")
            sys.exit(1)
        val = "" if sys.argv[-1] == "--clear" else sys.argv[-1]
        cmd_salutation(" ".join(sys.argv[2:-1]), val)
    elif cmd == "households":
        cmd_households(" ".join(sys.argv[2:]) if len(sys.argv) >= 3 else None)
    else:
        print(f"Unknown command: {cmd}")
        usage()
        sys.exit(1)


if __name__ == "__main__":
    main()
