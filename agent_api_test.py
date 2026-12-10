#!/usr/bin/env python3
"""End-to-end tests of the agent API through Flask's test client, on the YAML backend in a temp dir.
They also check that the existing endpoints keep working on YAML."""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

import pytz
import yaml

TMP = tempfile.TemporaryDirectory()
os.environ["NUDGE_STORE_PATH"] = TMP.name
os.environ["DEFAULT_USERS_PATH"] = os.path.join(TMP.name, "auth.yaml")
os.environ["NUDGE_SECURE_KEY_PATH"] = os.path.join(TMP.name, "secure.key")
os.environ["NUDGE_CONFIG_PATH"] = os.path.join(TMP.name, "config.yaml")
with open(os.environ["NUDGE_SECURE_KEY_PATH"], "w") as f:
    f.write("test-secure-key")
with open(os.environ["NUDGE_CONFIG_PATH"], "w") as f:
    yaml.safe_dump({"Email": {"Sender": "s@x", "RecepientLow": "l@x", "RecepientHigh": "h@x"},
                    "TimeZoneOffset": 0, "TimeZone": "US/Pacific", "PreservedWords": []}, f)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import server  # noqa: E402
import agent_api  # noqa: E402
from auth import project_tokens as pt  # noqa: E402

server.DB_IMPLEMENTATION = "yaml"
TZ = pytz.timezone("US/Pacific")
TODAY = datetime.now(TZ).date()


def day(offset):
    return (TODAY + timedelta(days=offset)).isoformat()


class AgentApiTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.client = server.app.test_client()

    def setUp(self):
        agent_api.limiter = pt.RateLimiter(limit=30, window=60)
        self.user = f"user{self._testMethodName}"
        r = self.client.post("/signup", json={"Username": self.user, "Password": "Secret123",
                                              "PasswordConfirm": "Secret123"})
        self.assertEqual(r.status_code, 200, r.json)
        self.session = {"X-Nudge-Token": r.json["token"]}
        # one project in progress with one event the user made; another project with its own event
        self.project = self.add(Title="Folsom trip", Description="Road trip", Date=day(-1), Time="09:00:00",
                                Kind="project", EndDate=day(5), ProjectType="car")
        self.other = self.add(Title="Tax season", Description="", Date=day(0), Time="09:00:00",
                              Kind="project", EndDate=day(30), ProjectType="document")
        self.mine = self.add(Title="Dinner at Burma Light", Description="", Date=day(1), Time="18:00:00",
                             ParentId=self.project)
        self.secret = self.add(Title="Submit taxes", Description="private", Date=day(2), Time="10:00:00",
                               ParentId=self.other)

    # helpers ------------------------------------------------------------

    def add(self, **fields):
        body = {"Link": "", "Priority": 2, **fields}
        r = self.client.post("/add_reminder", json=body, headers=self.session)
        self.assertEqual(r.status_code, 200, r.json)
        everything = self.client.get("/reminders?include=30", headers=self.session).json["reminders"]
        projects = self.client.get("/reminders?kind=project", headers=self.session).json["reminders"]
        return next(x["Id"] for x in everything + projects if x["Title"] == fields["Title"])

    def issue(self, project_id=None):
        r = self.client.post("/agent/token", json={"ProjectId": project_id or self.project}, headers=self.session)
        self.assertEqual(r.status_code, 200, r.json)
        return {"Authorization": f"Bearer {r.json['Token']}"}

    def show(self, agent):
        r = self.client.get("/agent/v1/project", headers=agent)
        self.assertEqual(r.status_code, 200, r.json)
        return r.json

    # tests --------------------------------------------------------------

    def test_existing_endpoints_still_work_on_yaml(self):
        listed = self.client.get("/reminders?include=30", headers=self.session).json["reminders"]
        self.assertTrue({"Folsom trip", "Dinner at Burma Light", "Submit taxes"} <= {x["Title"] for x in listed})
        page = self.client.get(f"/reminders?parent={self.project}", headers=self.session).json
        self.assertEqual([x["Title"] for x in page["reminders"]], ["Dinner at Burma Light"])
        r = self.client.post("/delete_reminder", json={"Id": self.secret}, headers=self.session)
        self.assertEqual(r.status_code, 200)

    def test_show_project_sees_only_its_project(self):
        data = self.show(self.issue())
        self.assertEqual(data["project"]["title"], "Folsom trip")
        self.assertEqual(data["project"]["status"], "in progress")
        self.assertEqual(data["project"]["end_date"], day(5))
        self.assertEqual(data["project"]["timezone"], "US/Pacific")
        self.assertEqual([e["title"] for e in data["events"]], ["Dinner at Burma Light"])
        self.assertEqual(data["events"][0]["date"], day(1))
        self.assertEqual(data["events"][0]["time"], "18:00")
        self.assertFalse(data["events"][0]["added_by_agent"])
        self.assertNotIn("Submit taxes", str(data))

    def test_add_event(self):
        agent = self.issue()
        r = self.client.post("/agent/v1/events", headers=agent, json={
            "title": "Flight UA 123", "description": "SFO -> SMF, conf ABC123", "date": day(2), "time": "7:05",
            "link": "https://united.com/abc", "priority": "high"})
        self.assertEqual(r.status_code, 201, r.json)
        self.assertEqual(r.json["event"]["time"], "07:05")
        self.assertTrue(r.json["event"]["added_by_agent"])
        # it is a real member of the project for the apps too
        page = self.client.get(f"/reminders?parent={self.project}", headers=self.session).json["reminders"]
        flight = next(x for x in page if x["Title"] == "Flight UA 123")
        self.assertEqual(flight["ParentId"], self.project)
        self.assertEqual(flight["Priority"], 1)

    def test_event_timezone_is_converted_to_the_projects(self):
        agent = self.issue()
        r = self.client.post("/agent/v1/events", headers=agent, json={
            "title": "Check in: hotel", "date": day(3), "time": "15:00", "timezone": "Asia/Seoul"})
        self.assertEqual(r.status_code, 201, r.json)
        seoul = pytz.timezone("Asia/Seoul").localize(datetime.combine(TODAY + timedelta(days=3),
                                                                      datetime.strptime("15:00", "%H:%M").time()))
        pacific = seoul.astimezone(TZ)
        self.assertEqual((r.json["event"]["date"], r.json["event"]["time"]),
                         (pacific.date().isoformat(), pacific.strftime("%H:%M")))
        bad = self.client.post("/agent/v1/events", headers=agent, json={
            "title": "x", "date": day(3), "time": "15:00", "timezone": "Mars/Base"})
        self.assertEqual(bad.status_code, 400)
        alone = self.client.patch(f"/agent/v1/events/{self.mine}", headers=agent, json={"timezone": "Asia/Seoul"})
        self.assertEqual(alone.status_code, 400)

    def test_add_event_rules(self):
        agent = self.issue()
        def post(**body):
            return self.client.post("/agent/v1/events", headers=agent,
                                    json={"title": "x", "date": day(1), "time": "10:00", **body})
        self.assertEqual(post(date=day(9)).status_code, 400)                 # outside the project
        self.assertIn("within the project", post(date=day(-3)).json["error"])
        self.assertEqual(post(time="25:00").status_code, 400)
        self.assertEqual(post(date="12/01/2026").status_code, 400)
        self.assertEqual(post(title="").status_code, 400)
        self.assertEqual(post(title="t" * 201).status_code, 400)
        self.assertEqual(post(link="javascript:alert(1)").status_code, 400)
        self.assertEqual(post(priority="urgent").status_code, 400)
        self.assertEqual(post(parent_id=self.other).status_code, 400)        # can't pick another project
        r = self.client.post("/agent/v1/events", headers=agent, json={"date": day(1), "time": "10:00"})
        self.assertEqual(r.status_code, 400)

    def test_edit_event(self):
        agent = self.issue()
        r = self.client.patch(f"/agent/v1/events/{self.mine}", headers=agent,
                              json={"time": "19:30", "description": "table for 4"})
        self.assertEqual(r.status_code, 200, r.json)
        self.assertEqual(r.json["event"]["time"], "19:30")
        self.assertEqual(r.json["event"]["date"], day(1))
        self.assertEqual(r.json["event"]["title"], "Dinner at Burma Light")
        # out of range, empty, another project's event, the project itself
        self.assertEqual(self.client.patch(f"/agent/v1/events/{self.mine}", headers=agent,
                                           json={"date": day(8)}).status_code, 400)
        self.assertEqual(self.client.patch(f"/agent/v1/events/{self.mine}", headers=agent, json={}).status_code, 400)
        self.assertEqual(self.client.patch(f"/agent/v1/events/{self.secret}", headers=agent,
                                           json={"title": "hacked"}).status_code, 404)
        self.assertEqual(self.client.patch(f"/agent/v1/events/{self.project}", headers=agent,
                                           json={"title": "renamed"}).status_code, 404)

    def test_delete_only_agent_added_events(self):
        agent = self.issue()
        self.assertEqual(self.client.delete(f"/agent/v1/events/{self.mine}", headers=agent).status_code, 403)
        self.assertEqual(self.client.delete(f"/agent/v1/events/{self.secret}", headers=agent).status_code, 404)
        added = self.client.post("/agent/v1/events", headers=agent,
                                 json={"title": "Hotel", "date": day(2), "time": "15:00"}).json["event"]["id"]
        self.assertEqual(self.client.delete(f"/agent/v1/events/{added}", headers=agent).status_code, 200)
        self.assertEqual([e["title"] for e in self.show(agent)["events"]], ["Dinner at Burma Light"])

    def test_modify_project(self):
        agent = self.issue()
        r = self.client.patch("/agent/v1/project", headers=agent, json={"description": "Folsom, 3 people"})
        self.assertEqual(r.status_code, 200, r.json)
        self.assertEqual(r.json["project"]["description"], "Folsom, 3 people")
        self.assertEqual(self.client.patch("/agent/v1/project", headers=agent,
                                           json={"title": "x"}).status_code, 400)
        # the dinner on day(1) would fall outside
        self.assertEqual(self.client.patch("/agent/v1/project", headers=agent,
                                           json={"end_date": day(0)}).status_code, 400)
        self.assertEqual(self.client.patch("/agent/v1/project", headers=agent,
                                           json={"end_date": day(7)}).json["project"]["end_date"], day(7))

    def test_changes_and_undo(self):
        agent = self.issue()
        added = self.client.post("/agent/v1/events", headers=agent,
                                 json={"title": "Flight", "date": day(2), "time": "08:00"}).json["event"]["id"]
        self.client.patch(f"/agent/v1/events/{self.mine}", headers=agent, json={"title": "Dinner moved"})
        self.client.patch("/agent/v1/project", headers=agent, json={"description": "changed"})
        changes = self.client.get(f"/agent/changes?project={self.project}", headers=self.session).json["Changes"]
        self.assertEqual([c["Action"] for c in changes], ["modify_project", "edit", "add"])
        self.assertIn("Flight", changes[2]["Summary"])
        # stored encrypted, shown decrypted
        raw = open(os.path.join(TMP.name, "project_changes.yaml")).read()
        self.assertNotIn("Flight", raw)
        self.assertIn("enc:v1:", raw)

        undo = lambda cid: self.client.post("/agent/changes/undo", json={"Id": cid}, headers=self.session)
        for c in changes:
            self.assertEqual(undo(c["Id"]).status_code, 200)
        self.assertEqual(undo(changes[0]["Id"]).status_code, 400)          # only once
        data = self.show(agent)
        self.assertEqual(data["project"]["description"], "Road trip")
        self.assertEqual([e["title"] for e in data["events"]], ["Dinner at Burma Light"])
        self.assertNotIn(added, [e["id"] for e in data["events"]])

    def test_undo_delete_restores_event(self):
        agent = self.issue()
        added = self.client.post("/agent/v1/events", headers=agent,
                                 json={"title": "Museum", "date": day(3), "time": "11:00"}).json["event"]["id"]
        self.client.delete(f"/agent/v1/events/{added}", headers=agent)
        delete = self.client.get(f"/agent/changes?project={self.project}", headers=self.session).json["Changes"][0]
        self.assertEqual(delete["Action"], "delete")
        self.client.post("/agent/changes/undo", json={"Id": delete["Id"]}, headers=self.session)
        self.assertIn("Museum", [e["title"] for e in self.show(agent)["events"]])

    def test_token_status_revoke_and_reissue(self):
        status = self.client.get(f"/agent/token?project={self.project}", headers=self.session).json
        self.assertFalse(status["Active"])
        old = self.issue()
        status = self.client.get(f"/agent/token?project={self.project}", headers=self.session).json
        self.assertTrue(status["Active"])
        self.assertTrue(status["ExpiresAt"].startswith(day(6)))           # end of the project's last day
        self.assertNotIn("Token", status)
        new = self.issue()                                                 # a new token replaces the old one
        self.assertEqual(self.client.get("/agent/v1/project", headers=old).status_code, 401)
        self.assertEqual(self.client.get("/agent/v1/project", headers=new).status_code, 200)
        self.client.post("/agent/token/revoke", json={"ProjectId": self.project}, headers=self.session)
        self.assertEqual(self.client.get("/agent/v1/project", headers=new).status_code, 401)

    def test_token_cannot_be_used_on_app_endpoints_or_other_users(self):
        agent = self.issue()
        token = agent["Authorization"].split()[1]
        self.assertEqual(self.client.get("/reminders", headers={"X-Nudge-Token": token}).status_code, 401)
        # another user can't issue a token for this project
        r = self.client.post("/signup", json={"Username": "mallory" + self.user, "Password": "Secret123",
                                              "PasswordConfirm": "Secret123"})
        other_session = {"X-Nudge-Token": r.json["token"]}
        self.assertEqual(self.client.post("/agent/token", json={"ProjectId": self.project},
                                          headers=other_session).status_code, 404)
        changes = self.client.get(f"/agent/changes?project={self.project}", headers=other_session).json
        self.assertEqual(changes["Changes"], [])

    def test_bad_tokens(self):
        self.assertEqual(self.client.get("/agent/v1/project").status_code, 401)
        self.assertEqual(self.client.get("/agent/v1/project",
                                         headers={"Authorization": "Bearer nudge_pt_nope"}).status_code, 401)
        agent = self.issue()
        store = pt.YamlTokenStore(TMP.name)
        sha = pt.sha256_hex(agent["Authorization"].split()[1])
        store._update(store.tokens_path, lambda rows: [r.update(expires_at="2000-01-01 00:00:00")
                                                       for r in rows if r["token_sha256"] == sha])
        r = self.client.get("/agent/v1/project", headers=agent)
        self.assertEqual(r.status_code, 401)
        self.assertIn("expired", r.json["error"])

    def test_rate_limit(self):
        agent = self.issue()
        codes = [self.client.get("/agent/v1/project", headers=agent).status_code for _ in range(31)]
        self.assertEqual(codes[:30], [200] * 30)
        self.assertEqual(codes[30], 429)
        r = self.client.get("/agent/v1/project", headers=agent)
        self.assertTrue(int(r.headers["Retry-After"]) > 0)

    def test_no_token_for_ended_project(self):
        ended = self.add(Title="Old trip", Description="", Date=day(-10), Time="09:00:00",
                         Kind="project", EndDate=day(-8), ProjectType="trip")
        r = self.client.post("/agent/token", json={"ProjectId": ended}, headers=self.session)
        self.assertEqual(r.status_code, 400)

    def test_deleted_project(self):
        agent = self.issue()
        self.client.post("/delete_reminder", json={"Id": self.project}, headers=self.session)
        self.assertEqual(self.client.get("/agent/v1/project", headers=agent).status_code, 404)

    def test_delete_account_works_and_drops_tokens(self):
        agent = self.issue()
        r = self.client.post("/delete_account", headers=self.session)
        self.assertEqual(r.status_code, 200, r.json)
        self.assertEqual(self.client.get("/agent/v1/project", headers=agent).status_code, 401)


    # home dashboard ---------------------------------------------------

    def dashboard(self):
        r = self.client.post("/agent/dashboard_token", headers=self.session)
        self.assertEqual(r.status_code, 200, r.json)
        self.assertTrue(r.json["Token"].startswith("nudge_rt_"))
        return {"Authorization": f"Bearer {r.json['Token']}"}

    def at(self, hours):
        t = datetime.now(TZ) + timedelta(hours=hours)
        return {"Date": t.date().isoformat(), "Time": t.strftime("%H:%M:00")}

    def test_upcoming_lists_next_48_hours_titles_only(self):
        self.add(Title="Soon", Description="secret notes", Link="https://x.example", **self.at(2))
        self.add(Title="Almost two days", Description="", **self.at(47))
        self.add(Title="Too far", Description="", **self.at(50))
        self.add(Title="Already past", Description="", **self.at(-3))
        self.add(Title="Daily pill", Description="", Repeat=1, **self.at(-23.5))   # next occurrence in ~30 min
        r = self.client.get("/agent/v1/upcoming", headers=self.dashboard())
        self.assertEqual(r.status_code, 200, r.json)
        titles = [e["title"] for e in r.json["events"]]
        self.assertIn("Soon", titles)
        self.assertIn("Almost two days", titles)
        self.assertIn("Daily pill", titles)
        self.assertNotIn("Too far", titles)
        self.assertNotIn("Already past", titles)
        self.assertNotIn("Folsom trip", titles)                            # projects aren't events
        self.assertEqual(titles.count("Daily pill"), 2)                    # in ~30 min and ~24.5 h
        when = [(e["date"], e["time"]) for e in r.json["events"]]
        self.assertEqual(when, sorted(when))
        self.assertEqual(r.json["timezone"], "US/Pacific")
        for e in r.json["events"]:
            self.assertEqual(set(e), {"title", "date", "time"})              # no notes, links or ids
        self.assertNotIn("secret notes", str(r.json))

    def test_dashboard_and_project_tokens_stay_apart(self):
        dash, agent = self.dashboard(), self.issue()
        self.assertEqual(self.client.get("/agent/v1/project", headers=dash).status_code, 401)
        self.assertEqual(self.client.post("/agent/v1/events", headers=dash,
                                          json={"title": "x", "date": day(1), "time": "10:00"}).status_code, 401)
        self.assertEqual(self.client.get("/agent/v1/upcoming", headers=agent).status_code, 401)
        token = dash["Authorization"].split()[1]
        self.assertEqual(self.client.get("/reminders", headers={"X-Nudge-Token": token}).status_code, 401)
        # a dashboard token doesn't show up as the project's token, and vice versa
        self.client.post("/agent/token/revoke", json={"ProjectId": self.project}, headers=self.session)
        self.assertEqual(self.client.get("/agent/v1/upcoming", headers=dash).status_code, 200)

    def test_dashboard_token_status_revoke_reissue(self):
        self.assertFalse(self.client.get("/agent/dashboard_token", headers=self.session).json["Active"])
        old = self.dashboard()
        status = self.client.get("/agent/dashboard_token", headers=self.session).json
        self.assertTrue(status["Active"])
        expires = datetime.strptime(status["ExpiresAt"], "%Y-%m-%d %H:%M:%S")
        self.assertGreater(expires, datetime.now() + timedelta(days=180))   # about 6 months
        new = self.dashboard()                                               # one per account
        self.assertEqual(self.client.get("/agent/v1/upcoming", headers=old).status_code, 401)
        self.assertEqual(self.client.get("/agent/v1/upcoming", headers=new).status_code, 200)
        self.client.post("/agent/dashboard_token/revoke", headers=self.session)
        self.assertEqual(self.client.get("/agent/v1/upcoming", headers=new).status_code, 401)
        self.assertFalse(self.client.get("/agent/dashboard_token", headers=self.session).json["Active"])


    # MCP ----------------------------------------------------------------

    def rpc(self, method, params=None, token=None, url_token=None, msg_id=1):
        body = {"jsonrpc": "2.0", "method": method, **({"id": msg_id} if msg_id is not None else {}),
                **({"params": params} if params is not None else {})}
        headers = {"Accept": "application/json, text/event-stream"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return self.client.post(f"/mcp/{url_token}" if url_token else "/mcp", json=body, headers=headers)

    def call(self, name, args, **kw):
        r = self.rpc("tools/call", {"name": name, "arguments": args}, **kw)
        self.assertEqual(r.status_code, 200, r.json)
        return r.json["result"]

    def test_mcp_handshake_with_header_or_url_token(self):
        token = self.issue()["Authorization"].split()[1]
        for kw in ({"token": token}, {"url_token": token}):
            r = self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                        "clientInfo": {"name": "test", "version": "1"}}, **kw)
            self.assertEqual(r.status_code, 200, r.json)
            res = r.json["result"]
            self.assertEqual(res["protocolVersion"], "2025-06-18")
            self.assertIn("tools", res["capabilities"])
            self.assertIn("timezone", res["instructions"])
            self.assertEqual(self.rpc("notifications/initialized", msg_id=None, **kw).status_code, 202)
            names = [t["name"] for t in self.rpc("tools/list", **kw).json["result"]["tools"]]
            self.assertEqual(names, ["get_project", "add_event", "edit_event", "delete_event", "update_project"])
        r = self.rpc("initialize", {"protocolVersion": "1999-01-01"}, token=token)
        self.assertEqual(r.json["result"]["protocolVersion"], "2025-06-18")      # falls back to a supported one

    def test_mcp_tools_work_like_rest(self):
        token = self.issue()["Authorization"].split()[1]
        data = self.call("get_project", {}, url_token=token)
        self.assertFalse(data["isError"])
        self.assertEqual(data["structuredContent"]["project"]["title"], "Folsom trip")
        added = self.call("add_event", {"title": "Hotel", "date": day(2), "time": "15:00",
                                        "timezone": "America/Los_Angeles", "link": "https://hotel.example"},
                          url_token=token)
        self.assertFalse(added["isError"], added)
        eid = added["structuredContent"]["event"]["id"]
        edited = self.call("edit_event", {"event_id": eid, "description": "conf 123"}, token=token)
        self.assertEqual(edited["structuredContent"]["event"]["description"], "conf 123")
        bad = self.call("add_event", {"title": "x", "date": day(20), "time": "10:00"}, token=token)
        self.assertTrue(bad["isError"])
        self.assertIn("within the project", bad["content"][0]["text"])
        mine = self.call("delete_event", {"event_id": self.mine}, token=token)
        self.assertTrue(mine["isError"])                                          # user-made: refused
        self.assertFalse(self.call("delete_event", {"event_id": eid}, token=token)["isError"])
        self.assertFalse(self.call("update_project", {"description": "via MCP"}, token=token)["isError"])
        changes = self.client.get(f"/agent/changes?project={self.project}", headers=self.session).json["Changes"]
        self.assertEqual([c["Action"] for c in changes], ["modify_project", "delete", "edit", "add"])
        self.assertIn("error", self.rpc("tools/call", {"name": "drop_tables", "arguments": {}}, token=token).json)
        self.assertEqual(self.rpc("resources/list", token=token).json["error"]["code"], -32601)

    def test_mcp_scope_and_auth(self):
        dash = self.dashboard()["Authorization"].split()[1]
        names = [t["name"] for t in self.rpc("tools/list", token=dash).json["result"]["tools"]]
        self.assertEqual(names, ["get_upcoming_events", "list_events", "add_event", "edit_event", "delete_event"])
        self.assertIn("events", self.call("get_upcoming_events", {}, token=dash)["structuredContent"])
        self.assertIn("error", self.rpc("tools/call", {"name": "get_project", "arguments": {}}, token=dash).json)
        self.assertEqual(self.rpc("tools/list").status_code, 401)
        self.assertEqual(self.rpc("tools/list", url_token="nudge_pt_nope").status_code, 401)
        self.assertEqual(self.client.get("/mcp").status_code, 405)
        self.assertEqual(self.client.post("/mcp", json={"hello": 1}).status_code, 400)


    # general token: read 31 days, 5 changes a day to its own events ----

    def general(self):
        return self.dashboard()

    def test_general_lists_31_days_with_details(self):
        auth = self.general()
        r = self.client.get(f"/agent/v1/general/events?from={day(0)}&to={day(3)}", headers=auth)
        self.assertEqual(r.status_code, 200, r.json)
        titles = {e["title"]: e for e in r.json["events"]}
        self.assertIn("Dinner at Burma Light", titles)
        dinner = titles["Dinner at Burma Light"]
        self.assertEqual(dinner["project"], "Folsom trip")
        self.assertFalse(dinner["added_by_token"])
        self.assertIn("id", dinner)
        self.assertEqual(r.json["changes_left_today"], 5)
        self.assertNotIn("Folsom trip", titles)                               # projects aren't listed
        for bad in (f"from={day(-1)}", f"to={day(32)}", f"from={day(3)}&to={day(1)}"):
            self.assertEqual(self.client.get(f"/agent/v1/general/events?{bad}", headers=auth).status_code, 400)

    def test_general_writes_only_its_own_events(self):
        auth = self.general()
        r = self.client.post("/agent/v1/general/events", headers=auth,
                             json={"title": "Call mom", "date": day(10), "time": "18:00", "link": "https://x.example"})
        self.assertEqual(r.status_code, 201, r.json)
        eid = r.json["event"]["id"]
        self.assertTrue(r.json["event"]["added_by_token"])
        self.assertEqual(r.json["event"]["project"], "")
        e = self.client.patch(f"/agent/v1/general/events/{eid}", headers=auth, json={"time": "19:00"})
        self.assertEqual(e.json["event"]["time"], "19:00")
        # not the user's own events, not project events, not the past
        self.assertEqual(self.client.patch(f"/agent/v1/general/events/{self.mine}", headers=auth,
                                           json={"title": "x"}).status_code, 403)
        self.assertEqual(self.client.delete(f"/agent/v1/general/events/{self.secret}", headers=auth).status_code, 403)
        self.assertEqual(self.client.delete(f"/agent/v1/general/events/{self.project}", headers=auth).status_code, 404)
        self.assertEqual(self.client.post("/agent/v1/general/events", headers=auth,
                                          json={"title": "x", "date": day(-1), "time": "10:00"}).status_code, 400)
        self.assertEqual(self.client.post("/agent/v1/general/events", headers=auth,
                                          json={"title": "x", "date": day(1), "time": "10:00",
                                                "parent_id": self.project}).status_code, 400)
        self.assertEqual(self.client.delete(f"/agent/v1/general/events/{eid}", headers=auth).status_code, 200)
        # every change is listed for the website, with undo
        changes = self.client.get("/agent/changes?project=", headers=self.session).json["Changes"]
        self.assertEqual([c["Action"] for c in changes], ["delete", "edit", "add"])
        self.client.post("/agent/changes/undo", json={"Id": changes[0]["Id"]}, headers=self.session)
        listed = self.client.get(f"/agent/v1/general/events?from={day(9)}&to={day(11)}", headers=auth).json
        self.assertEqual([x["title"] for x in listed["events"]], ["Call mom"])

    def test_general_five_changes_a_day(self):
        auth = self.general()
        codes = [self.client.post("/agent/v1/general/events", headers=auth,
                                  json={"title": f"Item {i}", "date": day(5), "time": "09:00"}).status_code
                 for i in range(6)]
        self.assertEqual(codes, [201] * 5 + [429])
        r = self.client.get(f"/agent/v1/general/events?from={day(5)}&to={day(5)}", headers=auth)
        self.assertEqual(r.status_code, 200)                                  # reading still works
        self.assertEqual(r.json["changes_left_today"], 0)
        eid = next(e["id"] for e in r.json["events"] if e["title"] == "Item 0")
        self.assertEqual(self.client.delete(f"/agent/v1/general/events/{eid}", headers=auth).status_code, 429)
        # a new token doesn't reset the day's budget
        fresh = self.general()
        self.assertEqual(self.client.post("/agent/v1/general/events", headers=fresh,
                                          json={"title": "x", "date": day(5), "time": "09:00"}).status_code, 429)

    def test_general_over_mcp(self):
        token = self.general()["Authorization"].split()[1]
        listed = self.call("list_events", {"from": day(0), "to": day(2)}, url_token=token)
        self.assertFalse(listed["isError"])
        self.assertEqual(listed["structuredContent"]["changes_left_today"], 5)
        added = self.call("add_event", {"title": "Dentist", "date": day(4), "time": "10:00"}, url_token=token)
        self.assertFalse(added["isError"], added)
        mine = self.call("edit_event", {"event_id": self.mine, "title": "x"}, url_token=token)
        self.assertTrue(mine["isError"])
        self.assertIn("only change or delete events it added", mine["content"][0]["text"])
        init = self.rpc("initialize", {"protocolVersion": "2025-06-18"}, url_token=token).json["result"]
        self.assertIn("5 changes a day", init["instructions"])


    # AI quick add with a screenshot -------------------------------------

    def test_add_reminder_ai_takes_an_image(self):
        from unittest.mock import patch
        seen = {}
        def fake(text, cfg, image_url=""):
            seen.update(text=text, image=image_url)
            return {"Title": "Dinner at Jungsik", "Description": "Conf 4471", "Date": day(5),
                    "Time": "19:30:00", "Link": "", "Location": ""}
        with patch.object(server.ai, "parse_reminder_from_text", side_effect=fake):
            r = self.client.post("/add_reminder_ai", json={"Text": "", "Image": "/9j/4AAQabc"}, headers=self.session)
            self.assertEqual(r.status_code, 200, r.json)
            self.assertEqual(seen, {"text": "", "image": "data:image/jpeg;base64,/9j/4AAQabc"})
            r = self.client.post("/add_reminder_ai", json={"Text": "an hour early", "Image": "iVBORw0K"},
                                 headers=self.session)
            self.assertEqual(seen["image"], "data:image/png;base64,iVBORw0K")
            self.assertEqual(seen["text"], "an hour early")
            self.assertEqual(self.client.post("/add_reminder_ai", json={"Text": ""}, headers=self.session).status_code, 400)
            big = self.client.post("/add_reminder_ai", json={"Image": "A" * (server.MAX_AI_IMAGE_B64 + 1)},
                                   headers=self.session)
            self.assertEqual(big.status_code, 413)
            r = self.client.post("/add_reminder_ai", json={"Text": "dentist tomorrow"}, headers=self.session)
            self.assertEqual((r.status_code, seen["image"]), (200, ""))        # text only, as before
        titles = [x["Title"] for x in self.client.get("/reminders?include=30", headers=self.session).json["reminders"]]
        self.assertIn("Dinner at Jungsik", titles)


    # project pictures ---------------------------------------------------

    def test_project_pictures(self):
        r = self.client.get("/reminders/project_images?type=car", headers=self.session)
        names = [x["name"] for x in r.json["images"]]
        self.assertEqual(names[0], "road_trip")
        self.assertIn("working", names)                                       # the general ones too
        self.assertTrue(r.json["images"][0]["url"].endswith("/full/road_trip.jpg"))
        self.assertTrue(r.json["images"][0]["thumb"].endswith("/thumb/road_trip.jpg"))
        ok = self.client.post("/reminders/project_image", json={"ProjectId": self.project, "Image": "road_trip_2"},
                              headers=self.session)
        self.assertEqual(ok.status_code, 200, ok.json)
        project = self.client.get(f"/reminders?parent={self.project}", headers=self.session).json["project"]
        self.assertEqual(project["Image"], "road_trip_2")
        # editing the project from an app that doesn't know about pictures keeps it
        self.add(Title="Folsom trip", Description="Road trip, edited", Date=day(-1), Time="09:00:00",
                 Kind="project", EndDate=day(5), ProjectType="car", Id=self.project)
        project = self.client.get(f"/reminders?parent={self.project}", headers=self.session).json["project"]
        self.assertEqual((project["Description"], project["Image"]), ("Road trip, edited", "road_trip_2"))
        self.assertEqual(self.client.post("/reminders/project_image", json={"ProjectId": self.project, "Image": "../x"},
                                          headers=self.session).status_code, 400)
        self.assertEqual(self.client.post("/reminders/project_image", json={"ProjectId": self.mine, "Image": "food"},
                                          headers=self.session).status_code, 404)        # events can't have one
        self.client.post("/reminders/project_image", json={"ProjectId": self.project, "Image": ""}, headers=self.session)
        project = self.client.get(f"/reminders?parent={self.project}", headers=self.session).json["project"]
        self.assertEqual(project["Image"], "")


if __name__ == "__main__":
    try:
        unittest.main()
    finally:
        TMP.cleanup()
