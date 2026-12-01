#!/usr/bin/env python3
"""
Server for Building Cleaning Coordinator.
Provides the Web Dashboard (GUI) and REST API using FastAPI.
"""

import contextlib
import csv
import os
import webbrowser

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

import cleaning

app = FastAPI(title="Building Cleaning Coordinator")

app.add_middleware(
    CORSMiddleware,  # type: ignore
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# --- Request Schemas ---
class YearMonthRequest(BaseModel):
    year_month: str
    force: bool = False


class DateHouseholdRequest(BaseModel):
    date: str
    household: str
    notes: str = ""


class UpdateRequest(BaseModel):
    date: str
    household: str
    status: str
    notes: str | None = None


class AssignRequest(BaseModel):
    from_date: str
    household: str
    to_saturday: str
    status: str = "confirmed"
    notes: str | None = None


class SalutationRequest(BaseModel):
    household: str
    salutation: str = ""


class ExcludeRequest(BaseModel):
    household: str
    reason: str = ""


class HouseholdRequest(BaseModel):
    household: str


class PreferSecondaryRequest(BaseModel):
    household: str
    prefer: bool = True


def _raise_http(exc: Exception):
    """Map domain exceptions to appropriate HTTP status codes."""
    if isinstance(exc, FileExistsError):
        raise HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, (FileNotFoundError, KeyError)):
        msg = exc.args[0] if exc.args else str(exc)
        raise HTTPException(status_code=404, detail=str(msg))
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=400, detail=str(exc))
    raise HTTPException(status_code=500, detail=str(exc))


# --- Helper to load HTML ---
def get_html_content() -> str:
    """Load HTML content from the external index.html file dynamically."""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    html_path = os.path.join(base_dir, "index.html")
    try:
        with open(html_path, encoding="utf-8") as f:
            return f.read()
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Error loading index.html: {str(e)}"
        ) from e


# --- HTML Dashboard ---
@app.get("/", response_class=HTMLResponse)
def read_root():
    return get_html_content()


# --- GET API Routes ---
@app.get("/api/config")
def get_config():
    cfg = cleaning.load_config()
    return {
        "app_title": cfg["app_title"],
        "app_subtitle": cfg["app_subtitle"],
        "building_name": cfg["building_name"],
        "cleaning_time": cfg["cleaning_time"],
        "cleaning_day": cfg["cleaning_day"],
        "min_households": cfg["min_households"],
        "ideal_households": cfg["ideal_households"],
        "salutation_style": cfg["salutation_style"],
        "directory_file": os.path.basename(cleaning.get_directory_path(cfg)),
    }


@app.get("/api/cycles")
def get_cycles():
    files = cleaning.get_all_cycle_files()
    cycles = []
    for path in files:
        ym = cleaning.parse_cycle_month_from_filename(path)
        if ym:
            cycles.append({"year_month": ym, "cycle_file": os.path.basename(path)})
    return cycles


@app.get("/api/status")
def get_status(cycle: str | None = None):
    try:
        data = cleaning.get_status_data(cycle_month=cycle)
    except Exception as e:
        _raise_http(e)
    if data is None:
        return {"cycle_file": None, "cycle_month": None, "empty": True, "overview": []}
    return data


@app.get("/api/records")
def get_records(cycle: str | None = None):
    cycle_file = cleaning.get_cycle_file(cycle)
    if not cycle_file or not os.path.exists(cycle_file):
        return []
    with open(cycle_file, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


@app.get("/api/suggest")
def get_suggest(date: str):
    try:
        return cleaning.get_suggestions_data(date)
    except Exception as e:
        _raise_http(e)


@app.get("/api/compose")
def get_compose(date: str, household: str):
    try:
        return cleaning.compose_message_data(date, household)
    except Exception as e:
        _raise_http(e)


@app.get("/api/households")
def get_households():
    try:
        return cleaning.load_tracker()
    except Exception as e:
        _raise_http(e)


@app.get("/api/history")
def get_history():
    history_path = cleaning.data_path(cleaning.HISTORY)
    if not os.path.exists(history_path):
        return []
    try:
        with open(history_path, encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    except Exception as e:
        _raise_http(e)


# --- POST API Routes ---
@app.post("/api/init")
def post_init():
    try:
        summary = cleaning.init_tracker()
        return {"success": True, "summary": summary}
    except Exception as e:
        _raise_http(e)


@app.post("/api/new-cycle")
def post_new_cycle(req: YearMonthRequest):
    try:
        result = cleaning.create_cycle(req.year_month, force=req.force)
        return {"success": True, **result}
    except Exception as e:
        _raise_http(e)


@app.post("/api/ask")
def post_ask(req: DateHouseholdRequest):
    try:
        row = cleaning.record_ask(req.date, req.household, notes=req.notes)
        return {"success": True, "record": row}
    except Exception as e:
        _raise_http(e)


@app.post("/api/update")
def post_update(req: UpdateRequest):
    try:
        row = cleaning.update_outreach_status(
            req.date, req.household, req.status, notes=req.notes
        )
        return {"success": True, "record": row}
    except Exception as e:
        _raise_http(e)


@app.post("/api/assign")
def post_assign(req: AssignRequest):
    try:
        row = cleaning.assign_saturday(
            req.from_date,
            req.household,
            req.to_saturday,
            status=req.status,
            notes=req.notes,
        )
        return {"success": True, "record": row}
    except Exception as e:
        _raise_http(e)


@app.post("/api/salutation")
def post_salutation(req: SalutationRequest):
    try:
        hh = cleaning.set_salutation(req.household, salutation=req.salutation)
        return {
            "success": True,
            "household": hh["Household"],
            "salutation": hh["Salutation"],
        }
    except Exception as e:
        _raise_http(e)


@app.post("/api/record")
def post_record(req: DateHouseholdRequest):
    try:
        res = cleaning.record_attendance(req.date, req.household)
        return {"success": True, **res}
    except Exception as e:
        _raise_http(e)


@app.post("/api/exclude")
def post_exclude(req: ExcludeRequest):
    try:
        hh = cleaning.set_exclude(req.household, exclude=True, reason=req.reason)
        return {"success": True, "household": hh["Household"]}
    except Exception as e:
        _raise_http(e)


@app.post("/api/unexclude")
def post_unexclude(req: HouseholdRequest):
    try:
        hh = cleaning.set_exclude(req.household, exclude=False)
        return {"success": True, "household": hh["Household"]}
    except Exception as e:
        _raise_http(e)


@app.post("/api/prefer-secondary")
def post_prefer_secondary(req: PreferSecondaryRequest):
    try:
        hh = cleaning.set_prefer_secondary(req.household, prefer=req.prefer)
        return {
            "success": True,
            "household": hh["Household"],
            "prefer_secondary": hh["Prefer_Secondary"],
        }
    except Exception as e:
        _raise_http(e)


# --- Entrypoint ---
def main():
    cfg = cleaning.load_config()
    port = int(os.environ.get("CLEANING_PORT") or cfg.get("dashboard_port", 7009))
    url = f"http://127.0.0.1:{port}/"
    print("==================================================")
    print(f"  {cfg['app_title']} running on: {url}")
    print("  Press Ctrl+C to stop the server.")
    print("==================================================")

    with contextlib.suppress(Exception):
        webbrowser.open(url)

    uvicorn.run("server:app", host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
