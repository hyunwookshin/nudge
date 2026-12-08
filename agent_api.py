"""Project-scoped API for chat agents, plus the endpoints the apps use to manage its tokens.

Agent endpoints (Authorization: Bearer <project token>) only ever see one project:
  GET    /agent/v1/project              the project and its events
  PATCH  /agent/v1/project              change its description / end date
  POST   /agent/v1/events               add an event (always inside this project's dates)
  PATCH  /agent/v1/events/<id>          edit one of the project's events
  DELETE /agent/v1/events/<id>          delete an event that an agent added

App endpoints (the usual X-Nudge-Token session):
  POST /agent/token          {ProjectId} -> new token (revokes the project's previous one)
  GET  /agent/token?project= status of the project's token (never the token itself)
  POST /agent/token/revoke   {ProjectId}
  GET  /agent/changes?project=   what agents changed, newest first
  POST /agent/changes/undo   {Id}

Home dashboard (one read-only token per account, about 6 months, made on the website):
  GET  /agent/v1/upcoming    (Bearer <dashboard token>) titles, dates and times of the next 48 hours
  POST /agent/dashboard_token, GET /agent/dashboard_token, POST /agent/dashboard_token/revoke
"""
import json
import re
import threading
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from functools import wraps

import pytz
from flask import Blueprint, g, jsonify, request

from auth import auth, crypto_utils, project_tokens as pt
from models import project, reminder

bp = Blueprint("agent", __name__)

MAX_TITLE = 200
MAX_DESCRIPTION = 4000
MAX_LINK = 2000
MAX_AGENT_EVENTS = 200          # events agents may add to one project
limiter = pt.RateLimiter(limit=30, window=60)

_deps = {}
_user_locks = defaultdict(threading.Lock)   # one write at a time per user from this API


UPCOMING_WINDOW = timedelta(hours=48)


def init(load_config, make_datasource, token_store, expand_repeating):
    """load_config() -> Config; make_datasource(cfg, user) -> DataSource; token_store(cfg) -> store;
    expand_repeating(reminders) -> reminders with each repeat as its own occurrence."""
    _deps.update(load_config=load_config, make_datasource=make_datasource, token_store=token_store,
                 expand_repeating=expand_repeating)


def error(message, status):
    return jsonify({"error": message}), status


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def tz_of(cfg):
    if cfg.getTimeZone():
        return pytz.timezone(cfg.getTimeZone())
    return timezone(timedelta(hours=cfg.getTimeZoneOffset()))


def tz_name(cfg):
    return cfg.getTimeZone() or f"UTC{cfg.getTimeZoneOffset():+g}"


def local(dt, cfg):
    return dt.astimezone(tz_of(cfg))


def to_utc(day, hm, cfg, tz=None):
    naive = datetime.combine(day, hm)
    tz = tz or tz_of(cfg)
    aware = tz.localize(naive) if hasattr(tz, "localize") else naive.replace(tzinfo=tz)
    return aware.astimezone(timezone.utc)


def enc_key(username):
    import hashlib
    return hashlib.sha256(auth.get_enc_key(username).encode("utf-8")).digest()


def seal(text, username):
    return crypto_utils.encrypt_text(text, enc_key(username))


def unseal(text, username):
    return crypto_utils.decrypt_text(text, enc_key(username)) if text else text


def project_span(p, cfg):
    return local(p.time, cfg).date(), project.parse_day(p.end_date)


def project_json(p, cfg, today):
    start, end = project_span(p, cfg)
    return {
        "title": p.title,
        "description": p.description,
        "start_date": start.isoformat(),
        "end_date": p.end_date,
        "timezone": tz_name(cfg),
        "status": "upcoming" if today < start else "ended" if today > end else "in progress",
    }


def event_json(r, cfg, agent_added):
    t = local(r.time, cfg)
    return {
        "id": r.id,
        "title": r.title,
        "description": r.description,
        "date": t.date().isoformat(),
        "time": t.strftime("%H:%M"),
        "link": r.link,
        "priority": "high" if r.priority <= 1 else "normal",
        "added_by_agent": agent_added,
    }


def text_field(data, key, limit, required=False):
    """(value, error): a trimmed string no longer than limit."""
    if key not in data or data[key] is None:
        return (None, f"'{key}' is required") if required else (None, None)
    value = data[key]
    if not isinstance(value, str):
        return None, f"'{key}' must be a string"
    value = value.strip()
    if required and not value:
        return None, f"'{key}' must not be empty"
    if len(value) > limit:
        return None, f"'{key}' is longer than {limit} characters"
    return value, None


def parse_date(text):
    day = project.parse_day(text) if isinstance(text, str) else None
    return day, None if day else "'date' must be YYYY-MM-DD"


def parse_hm(text):
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", text.strip()) if isinstance(text, str) else None
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        return None, "'time' must be HH:MM (24-hour)"
    return datetime.strptime(f"{int(m[1])}:{m[2]}", "%H:%M").time(), None


def parse_link(data):
    link, err = text_field(data, "link", MAX_LINK)
    if err or not link:
        return link, err
    if not re.match(r"^https?://", link, re.I):
        return None, "'link' must start with http:// or https://"
    return link, None


def parse_priority(data):
    if "priority" not in data:
        return None, None
    value = {"high": 1, "normal": 2}.get(data["priority"])
    return (value, None) if value else (None, "'priority' must be 'high' or 'normal'")


def agent_added_ids(store, username, project_id):
    """Events an agent added to the project (and that were not undone)."""
    return {c["event_id"] for c in store.project_changes(username, project_id)
            if c["action"] == "add" and not c.get("undone_at")}


def log_change(store, action, event_id, summary, before):
    store.add_change({
        "id": pt.new_change_id(),
        "username": g.username,
        "project_id": g.project_id,
        "token_sha256": g.token_sha,
        "event_id": event_id,
        "action": action,
        "summary": seal(summary, g.username),
        "before_json": seal(json.dumps(before), g.username) if before is not None else None,
        "created_at": pt.fmt_precise(datetime.now(timezone.utc)),
        "undone_at": None,
    })


def describe(r, cfg):
    t = local(r.time, cfg)
    return f"“{r.title}” on {t.strftime('%b')} {t.day} {t.strftime('%H:%M')}"


# ---------------------------------------------------------------------------
# Agent side
# ---------------------------------------------------------------------------

def require_token(scope):
    """The request's Bearer token must be usable and of this scope (project or dashboard)."""
    kind = "project" if scope == pt.SCOPE_PROJECT else "dashboard"
    def decorator(fn):
        return _token_wrapper(fn, scope, kind)
    return decorator


def authenticate(raw_token, scope=None):
    """Checks a token (rate limit, usable, scope if given) and sets g for the handlers.
    Returns (scope of the token, None) or (None, (error message, HTTP status, retry-after))."""
    token_sha = pt.sha256_hex(raw_token.strip())
    allowed, wait = limiter.allow(token_sha)
    if not allowed:
        return None, (f"Too many requests; retry in {wait} seconds", 429, wait)
    cfg = _deps["load_config"]()
    store = _deps["token_store"](cfg)
    rec = store.find_token(token_sha)
    now = pt.utc_now()
    if not pt.is_usable(rec, now) or (scope and pt.scope_of(rec) != scope):
        kind = "project" if scope == pt.SCOPE_PROJECT else "dashboard" if scope else "Nudge"
        return None, (f"This {kind} token is invalid, expired or revoked. Ask the user for a new one.", 401, 0)
    last = pt.parse(rec.get("last_used_at"))
    if last is None or now - last > timedelta(minutes=1):
        store.touch(token_sha, pt.fmt(now))
    g.username, g.project_id, g.token_sha = rec["username"], rec["project_id"], token_sha
    g.cfg, g.store = cfg, store
    return pt.scope_of(rec), None


def _token_wrapper(fn, scope, kind):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        header = request.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return error(f"Missing 'Authorization: Bearer <{kind} token>' header", 401)
        _, failure = authenticate(header[len("Bearer "):], scope)
        if failure:
            message, status, wait = failure
            resp, status = error(message, status)
            if wait:
                resp.headers["Retry-After"] = str(wait)
            return resp, status
        return fn(*args, **kwargs)
    return wrapper


def load_project():
    """(datasource, all reminders, the project) for the token's user; project is None if it is gone."""
    ds = _deps["make_datasource"](g.cfg, g.username)
    reminders = ds.loadReminders()
    proj = next((r for r in reminders if r.id == g.project_id and r.is_project()), None)
    return ds, reminders, proj


@bp.route("/agent/v1/project", methods=["GET"])
@require_token(pt.SCOPE_PROJECT)
def show_project():
    _, reminders, proj = load_project()
    if proj is None:
        return error("The project no longer exists", 404)
    today = local(pt.utc_now(), g.cfg).date()
    added = agent_added_ids(g.store, g.username, g.project_id)
    events = sorted((r for r in reminders if r.parent_id == g.project_id), key=lambda r: r.time)
    return jsonify({"project": project_json(proj, g.cfg, today),
                    "events": [event_json(r, g.cfg, r.id in added) for r in events]})


@bp.route("/agent/v1/project", methods=["PATCH"])
@require_token(pt.SCOPE_PROJECT)
def modify_project(data=None):
    data = (request.get_json(silent=True) or {}) if data is None else data
    unknown = set(data) - {"description", "end_date"}
    if unknown:
        return error(f"Only 'description' and 'end_date' can be changed (got {', '.join(sorted(unknown))})", 400)
    description, err = text_field(data, "description", MAX_DESCRIPTION)
    if err:
        return error(err, 400)
    with _user_locks[g.username]:
        ds, reminders, proj = load_project()
        if proj is None:
            return error("The project no longer exists", 404)
        before = {"Description": proj.description, "EndDate": proj.end_date}
        start, _ = project_span(proj, g.cfg)
        if "end_date" in data:
            end, err = parse_date(data["end_date"])
            if err:
                return error("'end_date' must be YYYY-MM-DD", 400)
            if project.check_project_dates(start, end.isoformat()):
                return error(project.BAD_END_DATE, 400)
            members = [local(r.time, g.cfg).date() for r in reminders if r.parent_id == g.project_id]
            outside = project.outside_members(members, start, end)
            if outside:
                return error(f"{outside} event(s) would fall outside the project's dates", 400)
            proj.end_date = end.isoformat()
        if description is not None:
            proj.description = description
        ds.storeReminders(reminders)
        changed = [k for k in ("description", "end_date") if k in data]
        log_change(g.store, "modify_project", g.project_id, f"Changed the project's {' and '.join(changed).replace('_', ' ')}", before)
    return jsonify({"project": project_json(proj, g.cfg, local(pt.utc_now(), g.cfg).date())})


def event_fields(data, creating):
    """Validated fields from the request: (dict, error)."""
    allowed = {"title", "description", "date", "time", "timezone", "link", "priority"}
    unknown = set(data) - allowed
    if unknown:
        return None, f"Unknown field(s): {', '.join(sorted(unknown))}"
    out = {}
    for key, limit in (("title", MAX_TITLE), ("description", MAX_DESCRIPTION)):
        value, err = text_field(data, key, limit, required=creating and key == "title")
        if err:
            return None, err
        if value is not None:
            out[key] = value
    if creating or "date" in data:
        if "date" not in data:
            return None, "'date' is required"
        out["date"], err = parse_date(data["date"])
        if err:
            return None, err
    if creating or "time" in data:
        if "time" not in data:
            return None, "'time' is required"
        out["time"], err = parse_hm(data["time"])
        if err:
            return None, err
    if data.get("timezone"):
        if not ("date" in out and "time" in out):
            return None, "'timezone' needs 'date' and 'time' with it"
        try:
            out["tz"] = pytz.timezone(data["timezone"])
        except (pytz.UnknownTimeZoneError, AttributeError, TypeError):
            return None, "'timezone' must be an IANA name such as 'Asia/Seoul'"
    link, err = parse_link(data)
    if err:
        return None, err
    if link is not None:
        out["link"] = link
    priority, err = parse_priority(data)
    if err:
        return None, err
    if priority is not None:
        out["priority"] = priority
    return out, None


@bp.route("/agent/v1/events", methods=["POST"])
@require_token(pt.SCOPE_PROJECT)
def add_event(data=None):
    data = (request.get_json(silent=True) or {}) if data is None else data
    fields, err = event_fields(data, creating=True)
    if err:
        return error(err, 400)
    with _user_locks[g.username]:
        ds, reminders, proj = load_project()
        if proj is None:
            return error("The project no longer exists", 404)
        start, _ = project_span(proj, g.cfg)
        utc = to_utc(fields["date"], fields["time"], g.cfg, fields.get("tz"))
        if project.check_member(local(utc, g.cfg).date(), start, proj.end_date):
            return error(f"The date must be within the project ({start.isoformat()} to {proj.end_date}, "
                         f"{tz_name(g.cfg)})", 400)
        if len(agent_added_ids(g.store, g.username, g.project_id)) >= MAX_AGENT_EVENTS:
            return error(f"Agents can add at most {MAX_AGENT_EVENTS} events to a project", 400)
        when = pt.fmt(utc)
        r = reminder.Reminder({
            "Title": fields["title"], "Description": fields.get("description", ""),
            "Time": when, "Read": when, "Link": fields.get("link", ""),
            "Priority": fields.get("priority", 2), "Closed": False, "Snooze": 0, "Repeat": 0,
            "Kind": reminder.KIND_EVENT, "ParentId": g.project_id, "Id": "",
        })
        reminders.append(r)
        ds.storeReminders(reminders)
        log_change(g.store, "add", r.id, f"Added {describe(r, g.cfg)}", None)
    return jsonify({"event": event_json(r, g.cfg, True)}), 201


def find_member(reminders, event_id):
    return next((r for r in reminders if r.id == event_id and r.parent_id == g.project_id
                 and not r.is_project()), None)


@bp.route("/agent/v1/events/<event_id>", methods=["PATCH"])
@require_token(pt.SCOPE_PROJECT)
def edit_event(event_id, data=None):
    data = (request.get_json(silent=True) or {}) if data is None else data
    fields, err = event_fields(data, creating=False)
    if err:
        return error(err, 400)
    if not fields:
        return error("Nothing to change", 400)
    with _user_locks[g.username]:
        ds, reminders, proj = load_project()
        if proj is None:
            return error("The project no longer exists", 404)
        r = find_member(reminders, event_id)
        if r is None:
            return error("No such event in this project", 404)
        before = r.toInfo()
        t = local(r.time, g.cfg)
        day, hm = fields.get("date", t.date()), fields.get("time", t.time().replace(second=0))
        start, _ = project_span(proj, g.cfg)
        utc = to_utc(day, hm, g.cfg, fields.get("tz"))
        if project.check_member(local(utc, g.cfg).date(), start, proj.end_date):
            return error(f"The date must be within the project ({start.isoformat()} to {proj.end_date}, "
                         f"{tz_name(g.cfg)})", 400)
        r.time = utc
        r.title = fields.get("title", r.title)
        r.description = fields.get("description", r.description)
        r.link = fields.get("link", r.link)
        r.priority = fields.get("priority", r.priority)
        ds.storeReminders(reminders)
        log_change(g.store, "edit", r.id, f"Edited {describe(r, g.cfg)}", before)
        added = r.id in agent_added_ids(g.store, g.username, g.project_id)
    return jsonify({"event": event_json(r, g.cfg, added)})


@bp.route("/agent/v1/events/<event_id>", methods=["DELETE"])
@require_token(pt.SCOPE_PROJECT)
def delete_event(event_id):
    with _user_locks[g.username]:
        ds, reminders, proj = load_project()
        if proj is None:
            return error("The project no longer exists", 404)
        r = find_member(reminders, event_id)
        if r is None:
            return error("No such event in this project", 404)
        if r.id not in agent_added_ids(g.store, g.username, g.project_id):
            return error("Agents can only delete events that an agent added; ask the user to delete this one", 403)
        ds.storeReminders([x for x in reminders if x is not r])
        log_change(g.store, "delete", r.id, f"Deleted {describe(r, g.cfg)}", r.toInfo())
    return jsonify({"deleted": event_id})


# ---------------------------------------------------------------------------
# App side (signed-in user)
# ---------------------------------------------------------------------------

def user_project(project_id):
    cfg = _deps["load_config"]()
    ds = _deps["make_datasource"](cfg, g.username)
    reminders = ds.loadReminders()
    proj = next((r for r in reminders if r.id == project_id and r.is_project()), None)
    return cfg, ds, reminders, proj


def local_str(text, cfg):
    dt = pt.parse(text)
    return local(dt, cfg).strftime("%Y-%m-%d %H:%M:%S") if dt else ""


@bp.route("/agent/token", methods=["POST"])
@auth.require_user
def issue_token():
    project_id = ((request.get_json(silent=True) or {}).get("ProjectId") or "").strip()
    cfg, _, _, proj = user_project(project_id)
    if proj is None:
        return jsonify({"message": project.NO_SUCH_PROJECT}), 404
    now = pt.utc_now()
    end = project.parse_day(proj.end_date)
    expires = pt.expiry_for(now, end, tz_of(cfg))
    if expires <= now:
        return jsonify({"message": "This project has already ended"}), 400
    store = _deps["token_store"](cfg)
    store.revoke_project(g.username, project_id, pt.fmt(now))
    raw, token_sha = pt.new_token()
    store.add_token({"token_sha256": token_sha, "username": g.username, "project_id": project_id,
                     "created_at": pt.fmt(now), "expires_at": pt.fmt(expires),
                     "revoked_at": None, "last_used_at": None, "scope": pt.SCOPE_PROJECT})
    return jsonify({"Token": raw, "ExpiresAt": local_str(pt.fmt(expires), cfg)}), 200


@bp.route("/agent/token", methods=["GET"])
@auth.require_user
def token_status():
    project_id = request.args.get("project", "")
    cfg = _deps["load_config"]()
    now = pt.utc_now()
    active = [r for r in _deps["token_store"](cfg).project_tokens(g.username, project_id) if pt.is_usable(r, now)]
    if not active:
        return jsonify({"Active": False}), 200
    r = max(active, key=lambda x: x["created_at"])
    return jsonify({"Active": True, "CreatedAt": local_str(r["created_at"], cfg),
                    "ExpiresAt": local_str(r["expires_at"], cfg),
                    "LastUsedAt": local_str(r.get("last_used_at"), cfg)}), 200


@bp.route("/agent/token/revoke", methods=["POST"])
@auth.require_user
def revoke_token():
    project_id = ((request.get_json(silent=True) or {}).get("ProjectId") or "").strip()
    cfg = _deps["load_config"]()
    _deps["token_store"](cfg).revoke_project(g.username, project_id, pt.fmt(pt.utc_now()))
    return jsonify({"message": "Token revoked"}), 200


@bp.route("/agent/changes", methods=["GET"])
@auth.require_user
def list_changes():
    project_id = request.args.get("project", "")
    cfg = _deps["load_config"]()
    rows = sorted(_deps["token_store"](cfg).project_changes(g.username, project_id),
                  key=lambda c: c["created_at"], reverse=True)[:100]
    return jsonify({"Changes": [{
        "Id": c["id"], "Action": c["action"], "Summary": unseal(c["summary"], g.username),
        "At": local_str(c["created_at"], cfg), "Undone": bool(c.get("undone_at")),
    } for c in rows]}), 200


@bp.route("/agent/changes/undo", methods=["POST"])
@auth.require_user
def undo_change():
    change_id = ((request.get_json(silent=True) or {}).get("Id") or "").strip()
    cfg = _deps["load_config"]()
    store = _deps["token_store"](cfg)
    c = store.find_change(g.username, change_id)
    if c is None:
        return jsonify({"message": "No such change"}), 404
    if c.get("undone_at"):
        return jsonify({"message": "Already undone"}), 400
    before = json.loads(unseal(c["before_json"], g.username)) if c.get("before_json") else None
    with _user_locks[g.username]:
        _, ds, reminders, proj = user_project(c["project_id"])
        if c["action"] == "add":
            reminders = [r for r in reminders if r.id != c["event_id"]]
        elif c["action"] in ("edit", "delete"):
            restored = reminder.Reminder(before)
            if proj is None:
                restored.parent_id = ""   # its project was deleted meanwhile
            reminders = [r for r in reminders if r.id != c["event_id"]] + [restored]
        elif c["action"] == "modify_project":
            if proj is None:
                return jsonify({"message": project.NO_SUCH_PROJECT}), 404
            start = local(proj.time, cfg).date()
            end = project.parse_day(before["EndDate"])
            members = [local(r.time, cfg).date() for r in reminders if r.parent_id == proj.id]
            if project.outside_members(members, start, end):
                return jsonify({"message": "Some events now fall outside the old end date; move them first"}), 409
            proj.description, proj.end_date = before["Description"], before["EndDate"]
        ds.storeReminders(reminders)
        store.mark_undone(change_id, pt.fmt(pt.utc_now()))
    return jsonify({"message": "Undone"}), 200


# ---------------------------------------------------------------------------
# Home dashboard: one read-only token per account
# ---------------------------------------------------------------------------

@bp.route("/agent/v1/upcoming", methods=["GET"])
@require_token(pt.SCOPE_UPCOMING)
def upcoming():
    """Titles, dates and times of the events in the next 48 hours (nothing else)."""
    ds = _deps["make_datasource"](g.cfg, g.username)
    now = pt.utc_now()
    events = [r for r in _deps["expand_repeating"](ds.loadReminders())
              if not r.is_project() and now <= r.time <= now + UPCOMING_WINDOW]
    events.sort(key=lambda r: r.time)
    return jsonify({
        "timezone": tz_name(g.cfg),
        "events": [{"title": r.title, "date": local(r.time, g.cfg).date().isoformat(),
                    "time": local(r.time, g.cfg).strftime("%H:%M")} for r in events],
    })


# The general token can also read the next 31 days and make up to 5 changes a day: add events
# (outside projects), and edit or delete only the events a general token added. Its changes are
# logged with project_id "" so the website can list and undo them.
GENERAL_READ_DAYS = 31
GENERAL_WRITES_PER_DAY = 5


def general_today():
    return local(pt.utc_now(), g.cfg).date()


def writes_today(store):
    today = general_today()
    return sum(1 for c in store.project_changes(g.username, "")
               if local(pt.parse(c["created_at"]), g.cfg).date() == today)


def check_write_budget():
    """An error response when today's 5 changes are used up, else None."""
    if writes_today(g.store) >= GENERAL_WRITES_PER_DAY:
        return error(f"The daily limit of {GENERAL_WRITES_PER_DAY} changes is used up; it resets at midnight "
                     f"({tz_name(g.cfg)}). Tell the user.", 429)
    return None


def general_event_json(r, own, projects):
    e = event_json(r, g.cfg, own)
    e.pop("added_by_agent")
    e["added_by_token"] = own
    e["project"] = projects.get(r.parent_id, "")
    e["repeating"] = bool(r.repeat)
    if r.repeat:
        e["id"] = re.sub(r"_r\d+$", "", r.id)     # the series; an occurrence can't be changed on its own
    return e


@bp.route("/agent/v1/general/events", methods=["GET"])
@require_token(pt.SCOPE_UPCOMING)
def general_list(query=None):
    """Events between ?from and ?to (YYYY-MM-DD, default the next 7 days), within the next 31 days."""
    query = request.args if query is None else query
    today = general_today()
    last = today + timedelta(days=GENERAL_READ_DAYS)
    start = project.parse_day(str(query.get("from") or "")) or today
    end = project.parse_day(str(query.get("to") or "")) or min(today + timedelta(days=7), last)
    if start < today or end > last or end < start:
        return error(f"'from'..'to' must fall within {today.isoformat()}..{last.isoformat()}", 400)
    ds = _deps["make_datasource"](g.cfg, g.username)
    reminders = ds.loadReminders()
    projects = {r.id: r.title for r in reminders if r.is_project()}
    own = agent_added_ids(g.store, g.username, "")
    events = [r for r in _deps["expand_repeating"](reminders)
              if not r.is_project() and start <= local(r.time, g.cfg).date() <= end]
    events.sort(key=lambda r: r.time)
    return jsonify({"timezone": tz_name(g.cfg), "from": start.isoformat(), "to": end.isoformat(),
                    "changes_left_today": max(0, GENERAL_WRITES_PER_DAY - writes_today(g.store)),
                    "events": [general_event_json(r, r.id in own, projects) for r in events]})


@bp.route("/agent/v1/general/events", methods=["POST"])
@require_token(pt.SCOPE_UPCOMING)
def general_add(data=None):
    data = (request.get_json(silent=True) or {}) if data is None else data
    fields, err = event_fields(data, creating=True)
    if err:
        return error(err, 400)
    with _user_locks[g.username]:
        if (blocked := check_write_budget()):
            return blocked
        utc = to_utc(fields["date"], fields["time"], g.cfg, fields.get("tz"))
        if utc < pt.utc_now():
            return error("The event can't be in the past", 400)
        ds = _deps["make_datasource"](g.cfg, g.username)
        reminders = ds.loadReminders()
        when = pt.fmt(utc)
        r = reminder.Reminder({
            "Title": fields["title"], "Description": fields.get("description", ""),
            "Time": when, "Read": when, "Link": fields.get("link", ""),
            "Priority": fields.get("priority", 2), "Closed": False, "Snooze": 0, "Repeat": 0,
            "Kind": reminder.KIND_EVENT, "ParentId": "", "Id": "",
        })
        reminders.append(r)
        ds.storeReminders(reminders)
        log_change(g.store, "add", r.id, f"Added {describe(r, g.cfg)}", None)
    return jsonify({"event": general_event_json(r, True, {})}), 201


def find_own(reminders, event_id):
    """(event, error response): only events a general token added may be changed."""
    r = next((x for x in reminders if x.id == event_id and not x.is_project()), None)
    if r is None:
        return None, error("No such event", 404)
    if r.id not in agent_added_ids(g.store, g.username, ""):
        return None, error("This token can only change or delete events it added; ask the user to change this one", 403)
    return r, None


@bp.route("/agent/v1/general/events/<event_id>", methods=["PATCH"])
@require_token(pt.SCOPE_UPCOMING)
def general_edit(event_id, data=None):
    data = (request.get_json(silent=True) or {}) if data is None else data
    fields, err = event_fields(data, creating=False)
    if err:
        return error(err, 400)
    if not fields:
        return error("Nothing to change", 400)
    with _user_locks[g.username]:
        ds = _deps["make_datasource"](g.cfg, g.username)
        reminders = ds.loadReminders()
        r, failure = find_own(reminders, event_id)
        if failure:
            return failure
        if (blocked := check_write_budget()):
            return blocked
        before = r.toInfo()
        t = local(r.time, g.cfg)
        utc = to_utc(fields.get("date", t.date()), fields.get("time", t.time().replace(second=0)),
                     g.cfg, fields.get("tz"))
        if "date" in fields or "time" in fields:
            if utc < pt.utc_now():
                return error("The event can't be moved into the past", 400)
            r.time = utc
        r.title = fields.get("title", r.title)
        r.description = fields.get("description", r.description)
        r.link = fields.get("link", r.link)
        r.priority = fields.get("priority", r.priority)
        ds.storeReminders(reminders)
        log_change(g.store, "edit", r.id, f"Edited {describe(r, g.cfg)}", before)
    return jsonify({"event": general_event_json(r, True, {})})


@bp.route("/agent/v1/general/events/<event_id>", methods=["DELETE"])
@require_token(pt.SCOPE_UPCOMING)
def general_delete(event_id):
    with _user_locks[g.username]:
        ds = _deps["make_datasource"](g.cfg, g.username)
        reminders = ds.loadReminders()
        r, failure = find_own(reminders, event_id)
        if failure:
            return failure
        if (blocked := check_write_budget()):
            return blocked
        ds.storeReminders([x for x in reminders if x is not r])
        log_change(g.store, "delete", r.id, f"Deleted {describe(r, g.cfg)}", r.toInfo())
    return jsonify({"deleted": event_id})


def dashboard_tokens(store):
    return [r for r in store.project_tokens(g.username, "") if pt.scope_of(r) == pt.SCOPE_UPCOMING]


@bp.route("/agent/dashboard_token", methods=["POST"])
@auth.require_user
def issue_dashboard_token():
    cfg = _deps["load_config"]()
    store = _deps["token_store"](cfg)
    now = pt.utc_now()
    store.revoke_project(g.username, "", pt.fmt(now))
    raw, token_sha = pt.new_token(pt.DASHBOARD_PREFIX)
    expires = now + pt.DASHBOARD_LIFETIME
    store.add_token({"token_sha256": token_sha, "username": g.username, "project_id": "",
                     "created_at": pt.fmt(now), "expires_at": pt.fmt(expires),
                     "revoked_at": None, "last_used_at": None, "scope": pt.SCOPE_UPCOMING})
    return jsonify({"Token": raw, "ExpiresAt": local_str(pt.fmt(expires), cfg)}), 200


@bp.route("/agent/dashboard_token", methods=["GET"])
@auth.require_user
def dashboard_token_status():
    cfg = _deps["load_config"]()
    now = pt.utc_now()
    active = [r for r in dashboard_tokens(_deps["token_store"](cfg)) if pt.is_usable(r, now)]
    if not active:
        return jsonify({"Active": False}), 200
    r = max(active, key=lambda x: x["created_at"])
    return jsonify({"Active": True, "CreatedAt": local_str(r["created_at"], cfg),
                    "ExpiresAt": local_str(r["expires_at"], cfg),
                    "LastUsedAt": local_str(r.get("last_used_at"), cfg)}), 200


@bp.route("/agent/dashboard_token/revoke", methods=["POST"])
@auth.require_user
def revoke_dashboard_token():
    cfg = _deps["load_config"]()
    _deps["token_store"](cfg).revoke_project(g.username, "", pt.fmt(pt.utc_now()))
    return jsonify({"message": "Token revoked"}), 200
