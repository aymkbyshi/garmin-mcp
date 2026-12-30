"""Read-only Garmin Connect MCP server for ChatGPT (developer mode) and other MCP clients.

Env vars:
  AUTH_MODE              github (default) | none
  BASE_URL               public https URL of this server, e.g. https://garmin-mcp.fly.dev
  GITHUB_CLIENT_ID / GITHUB_CLIENT_SECRET   GitHub OAuth App credentials
  ALLOWED_GITHUB_LOGINS  comma-separated GitHub usernames allowed to call tools (required for github mode)
  JWT_SIGNING_KEY        random secret for FastMCP-issued tokens (keeps sessions valid across restarts)
  GARMIN_TOKEN_PATH      token file path (default ~/.garmin-mcp/garmin_tokens.json)
  GARMIN_TOKENS          inline token JSON used to seed the token file on first start
  TZ_NAME                timezone for "today" (default Asia/Tokyo)
  HOST / PORT            bind address (default 0.0.0.0:8000)
"""

from __future__ import annotations

import datetime as dt
import logging
import os
from typing import Annotated, Any
from zoneinfo import ZoneInfo

import anyio
from fastmcp import FastMCP
from fastmcp.server.middleware import AuthMiddleware
from mcp.types import ToolAnnotations
from pydantic import Field

from garmin_mcp.garmin_client import session

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger("garmin_mcp")

TZ = ZoneInfo(os.getenv("TZ_NAME", "Asia/Tokyo"))
MAX_LIST_ITEMS = 60  # longer lists (time series) are dropped unless include_timeseries=True
MAX_RANGE_DAYS = 92

DateStr = Annotated[str | None, Field(description="YYYY-MM-DD. Defaults to today in the server timezone.")]
ReqDate = Annotated[str, Field(description="YYYY-MM-DD")]
Timeseries = Annotated[
    bool, Field(description="Include long time-series arrays (large payload). Default false = summary only.")
]
READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)


# ---------------------------------------------------------------- helpers


def _date(value: str | None) -> str:
    if not value:
        return dt.datetime.now(TZ).date().isoformat()
    return dt.date.fromisoformat(value).isoformat()


def _range(start: str, end: str | None) -> tuple[str, str]:
    s = dt.date.fromisoformat(start)
    e = dt.date.fromisoformat(end) if end else s
    if e < s:
        raise ValueError("end_date must be on or after start_date")
    if (e - s).days > MAX_RANGE_DAYS:
        raise ValueError(f"Date range too long (max {MAX_RANGE_DAYS} days). Split the request.")
    return s.isoformat(), e.isoformat()


def _slim(obj: Any, keep_timeseries: bool = False) -> Any:
    """Drop None values and replace long lists with a placeholder to keep responses small."""
    if isinstance(obj, dict):
        return {k: _slim(v, keep_timeseries) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        if not keep_timeseries and len(obj) > MAX_LIST_ITEMS:
            return f"[{len(obj)} items omitted; call again with include_timeseries=true]"
        return [_slim(v, keep_timeseries) for v in obj]
    return obj


async def _call(fn, keep_timeseries: bool = False) -> Any:
    result = await anyio.to_thread.run_sync(session.call, fn)
    return _slim(result, keep_timeseries)


ACTIVITY_FIELDS = (
    "activityId",
    "activityName",
    "startTimeLocal",
    "activityType",
    "distance",
    "duration",
    "movingDuration",
    "elevationGain",
    "averageSpeed",
    "averageHR",
    "maxHR",
    "calories",
    "averageRunningCadenceInStepsPerMinute",
    "avgPower",
    "normPower",
    "aerobicTrainingEffect",
    "anaerobicTrainingEffect",
    "trainingEffectLabel",
    "activityTrainingLoad",
    "vO2MaxValue",
    "locationName",
)


def _activity_summary(a: dict[str, Any]) -> dict[str, Any]:
    out = {k: a.get(k) for k in ACTIVITY_FIELDS if a.get(k) is not None}
    if isinstance(out.get("activityType"), dict):
        out["activityType"] = out["activityType"].get("typeKey")
    return out


# ---------------------------------------------------------------- server


def _build_auth():
    mode = os.getenv("AUTH_MODE", "github").lower()
    if mode == "none":
        logger.warning("AUTH_MODE=none: server is UNAUTHENTICATED. Use only on localhost.")
        return None, []
    if mode != "github":
        raise RuntimeError(f"Unknown AUTH_MODE: {mode}")

    from fastmcp.server.auth.providers.github import GitHubProvider

    allowed = {u.strip().lower() for u in os.getenv("ALLOWED_GITHUB_LOGINS", "").split(",") if u.strip()}
    if not allowed:
        raise RuntimeError("ALLOWED_GITHUB_LOGINS is required in github mode (otherwise any GitHub user gets in).")

    provider = GitHubProvider(
        client_id=os.environ["GITHUB_CLIENT_ID"],
        client_secret=os.environ["GITHUB_CLIENT_SECRET"],
        base_url=os.environ["BASE_URL"],
        jwt_signing_key=os.environ["JWT_SIGNING_KEY"],
    )

    def only_allowed_users(ctx) -> bool:
        login = (ctx.token.claims.get("login") or "").lower() if ctx.token else ""
        return login in allowed

    return provider, [AuthMiddleware(auth=only_allowed_users)]


_auth, _middleware = _build_auth()

mcp = FastMCP(
    name="garmin",
    instructions=(
        "Read-only access to the owner's Garmin Connect data (activities, sleep, HRV, stress, "
        "body battery, training status, body composition). Dates are YYYY-MM-DD in the "
        f"{TZ.key} timezone. Distances are meters, durations seconds, speeds m/s unless noted."
    ),
    auth=_auth,
    middleware=_middleware,
)


@mcp.tool(annotations=READ_ONLY)
async def get_profile() -> dict[str, Any]:
    """Owner's Garmin profile basics (name, unit system, timezone) and the server's current date."""
    return await _call(
        lambda g: {
            "full_name": g.get_full_name(),
            "unit_system": g.get_unit_system(),
            "user_timezone": g.get_user_timezone(),
            "server_today": _date(None),
        }
    )


@mcp.tool(annotations=READ_ONLY)
async def get_daily_summary(date: DateStr = None) -> dict[str, Any]:
    """Daily totals: steps, calories, distance, floors, resting/min/max HR, stress, body battery, intensity minutes."""
    d = _date(date)
    return await _call(lambda g: g.get_user_summary(d))


@mcp.tool(annotations=READ_ONLY)
async def list_activities(
    start_date: ReqDate,
    end_date: DateStr = None,
    activity_type: Annotated[
        str | None,
        Field(description="Optional filter: running, cycling, swimming, hiking, walking, fitness_equipment, ..."),
    ] = None,
) -> list[dict[str, Any]]:
    """Activities between two dates (summary fields only). Use get_activity for full detail."""
    s, e = _range(start_date, end_date or _date(None))
    acts = await anyio.to_thread.run_sync(session.call, lambda g: g.get_activities_by_date(s, e, activity_type))
    return [_activity_summary(a) for a in acts or []]


@mcp.tool(annotations=READ_ONLY)
async def get_recent_activities(
    limit: Annotated[int, Field(ge=1, le=50, description="Number of most recent activities")] = 10,
) -> list[dict[str, Any]]:
    """Most recent activities, newest first (summary fields only)."""
    acts = await anyio.to_thread.run_sync(session.call, lambda g: g.get_activities(0, limit))
    return [_activity_summary(a) for a in acts or []]


@mcp.tool(annotations=READ_ONLY)
async def get_activity(
    activity_id: Annotated[int, Field(description="activityId from list_activities")],
    include_splits: Annotated[bool, Field(description="Include lap/split data")] = True,
    include_hr_zones: Annotated[bool, Field(description="Include time in HR zones")] = True,
) -> dict[str, Any]:
    """Full detail for one activity, optionally with splits and heart-rate zone distribution."""

    def fetch(g):
        aid = str(activity_id)
        out: dict[str, Any] = {"activity": g.get_activity(aid)}
        if include_splits:
            out["splits"] = g.get_activity_splits(aid)
        if include_hr_zones:
            out["hr_zones"] = g.get_activity_hr_in_timezones(aid)
        return out

    return await _call(fetch)


@mcp.tool(annotations=READ_ONLY)
async def get_sleep(date: DateStr = None, include_timeseries: Timeseries = False) -> dict[str, Any]:
    """Sleep for the night ending on `date`: duration, stages, sleep score, overnight HRV/respiration/SpO2."""
    d = _date(date)
    return await _call(lambda g: g.get_sleep_data(d), include_timeseries)


@mcp.tool(annotations=READ_ONLY)
async def get_hrv(date: DateStr = None, include_timeseries: Timeseries = False) -> dict[str, Any] | None:
    """Overnight HRV summary (last-night average, weekly average, baseline, status)."""
    d = _date(date)
    return await _call(lambda g: g.get_hrv_data(d), include_timeseries)


@mcp.tool(annotations=READ_ONLY)
async def get_stress(date: DateStr = None, include_timeseries: Timeseries = False) -> dict[str, Any]:
    """All-day stress summary (average/max stress, time in stress levels)."""
    d = _date(date)
    return await _call(lambda g: g.get_stress_data(d), include_timeseries)


@mcp.tool(annotations=READ_ONLY)
async def get_heart_rate(date: DateStr = None, include_timeseries: Timeseries = False) -> dict[str, Any]:
    """Heart rate for a day: resting, min, max, 7-day resting average (intraday samples only if requested)."""
    d = _date(date)
    return await _call(lambda g: g.get_heart_rates(d), include_timeseries)


@mcp.tool(annotations=READ_ONLY)
async def get_body_battery(
    start_date: DateStr = None, end_date: DateStr = None, include_timeseries: Timeseries = False
) -> list[dict[str, Any]]:
    """Body Battery charged/drained per day for a date range."""
    s, e = _range(_date(start_date), end_date)
    return await _call(lambda g: g.get_body_battery(s, e), include_timeseries)


@mcp.tool(annotations=READ_ONLY)
async def get_training_status(date: DateStr = None) -> dict[str, Any]:
    """Training status, acute/chronic load, load focus, VO2max and training readiness for a day."""
    d = _date(date)

    def fetch(g):
        return {
            "training_status": g.get_training_status(d),
            "training_readiness": g.get_training_readiness(d),
            "max_metrics": g.get_max_metrics(d),
        }

    return await _call(fetch)


@mcp.tool(annotations=READ_ONLY)
async def get_race_predictions() -> dict[str, Any]:
    """Garmin's current predicted 5K / 10K / half marathon / marathon times (seconds)."""
    return await _call(lambda g: g.get_race_predictions())


@mcp.tool(annotations=READ_ONLY)
async def get_body_composition(start_date: ReqDate, end_date: DateStr = None) -> dict[str, Any]:
    """Weight, BMI, body fat, muscle mass etc. for a date range (from Garmin Index scale or manual entries)."""
    s, e = _range(start_date, end_date)
    return await _call(lambda g: g.get_body_composition(s, e))


@mcp.tool(annotations=READ_ONLY)
async def get_daily_trends(
    start_date: ReqDate,
    end_date: DateStr = None,
) -> dict[str, Any]:
    """Day-by-day trends over a range: resting HR, sleep scores, stress, body battery, steps (for weekly reviews)."""
    s, e = _range(start_date, end_date or _date(None))

    def fetch(g):
        return {
            "resting_hr": g.get_rhr_daily(s, e),
            "sleep_scores": g.get_sleep_scores_daily(s, e),
            "stress": g.get_daily_stress_stats(s, e),
            "body_battery": g.get_daily_body_battery_stats(s, e),
            "steps": g.get_daily_steps(s, e),
        }

    return await _call(fetch, keep_timeseries=True)


def main() -> None:
    mcp.run(
        transport="http",
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "8000")),
        path="/mcp",
    )


if __name__ == "__main__":
    main()
