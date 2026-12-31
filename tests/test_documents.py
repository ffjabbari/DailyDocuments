"""DailyDocuments 1a (Docs/007 FR-D01 to FR-D11), against an in-memory table and a fake Google that records every call."""
import copy
import json
import struct
import urllib.parse
from datetime import UTC, datetime
import pytest
from dailydocuments import agent, google, templates
from dailydocuments.handlers import Ctx, NotConnected, UserError, digest, handle_inbox, route, sync
from dailydocuments.store import Index
MON = datetime(2026, 12, 28, 15, 0, tzinfo=UTC)
S = {"google/client-id": "cid", "secret/google/client-secret": "csecret", "secret/google/refresh-token": "rt"}


class MemTable:
    def __init__(self):
        self.items = {}

    def put(self, item, if_absent=False):
        k = (item["PK"], item["SK"])
        if if_absent and k in self.items:
            return False
        self.items[k] = copy.deepcopy(item)
        return True

    def get(self, pk, sk):
        return copy.deepcopy(self.items.get((pk, sk)))

    def delete(self, pk, sk):
        self.items.pop((pk, sk), None)

    def query(self, pk, sk_prefix=""):
        return [copy.deepcopy(v) for (p, s), v in self.items.items() if p == pk and s.startswith(sk_prefix)]


WORDS = ["moodle", "budget", "contract", "termination", "demo", "bank"]


def embed(text):
    return struct.pack(f"<{len(WORDS) + 1}f", *([float(text.lower().count(w)) for w in WORDS] + [0.01]))


class FakeGoogle:
    """Answers like Drive, Docs and Sheets for the calls the app makes; records them."""
    def __init__(self, files=None):
        self.calls, self.n = [], 0
        self.files = {f["id"]: f for f in (files or [])}
        self.texts = {}

    def __call__(self, method, url, headers=None, body=None, timeout=25):
        self.calls.append((method, url, body))
        u = urllib.parse.urlparse(url)
        q = dict(urllib.parse.parse_qsl(u.query))
        j = json.loads(body) if body and body[:1] in (b"{", b"[") else None
        if url.startswith(google.TOKEN_URL):
            form = dict(urllib.parse.parse_qsl(body.decode()))
            if form.get("refresh_token") == "revoked":
                return 400, b'{"error": "invalid_grant"}'
            if form.get("grant_type") == "authorization_code":
                return 200, b'{"access_token": "at", "refresh_token": "new-rt", "expires_in": 3600}'
            return 200, b'{"access_token": "at", "expires_in": 3600}'
        assert headers["authorization"] == "Bearer at"
        path = u.path
        if method == "GET" and path.endswith("/files") and "q" in q:
            fs = sorted(self.files.values(), key=lambda f: f["modifiedTime"], reverse=True)
            if "modifiedTime >" in q["q"]:
                since = q["q"].split("modifiedTime > '")[1].split("'")[0]
                fs = [f for f in fs if f["modifiedTime"] > since]
            return 200, json.dumps({"files": fs}).encode()
        if method == "GET" and path.endswith("/export"):
            fid = path.split("/")[-2]
            if q["mimeType"] == "application/pdf":
                return 200, b"%PDF-1.4 fake"
            return 200, self.texts.get(fid, f"text of {fid}").encode()
        if method == "GET" and path.endswith("/comments"):
            return 200, json.dumps({"comments": [{"resolved": False, "author": {"me": False}, "replies": []},
                                                 {"resolved": False, "author": {"me": False}, "replies": [{"author": {"me": True}}]},
                                                 {"resolved": True, "author": {"me": False}}]}).encode()
        if method == "GET" and "fields=trashed" in url:
            fid = path.split("/")[-1]
            return 200, json.dumps({"trashed": self.files.get(fid, {}).get("trashed", False)}).encode()
        if method == "POST" and path.endswith("/copy"):
            self.n += 1
            fid = f"copy{self.n:08d}xx"
            self.texts[fid] = self.texts.get(path.split("/")[-2], "converted text")
            return 200, json.dumps({"id": fid, "name": (j or {}).get("name", "copy"), "webViewLink": f"https://docs/{fid}", "modifiedTime": "2026-12-28T16:00:00Z"}).encode()
        if method == "DELETE":
            return 204, b""
        if method == "POST" and (path.endswith("/files") or "upload" in url):
            self.n += 1
            fid = f"new{self.n:08d}xxx"
            name = (j or {}).get("name") if j else json.loads(body.split(b"\r\n\r\n")[1].split(b"\r\n")[0])["name"]
            return 200, json.dumps({"id": fid, "name": name, "mimeType": (j or {}).get("mimeType", "application/pdf"),
                                    "webViewLink": f"https://docs/{fid}", "modifiedTime": "2026-12-28T16:00:00Z"}).encode()
        if method == "POST" and ":batchUpdate" in path:
            reps = [{"replaceAllText": {"occurrencesChanged": 1}} for r in j["requests"] if "replaceAllText" in r]
            return 200, json.dumps({"replies": reps}).encode()
        if method == "PUT" and "/values/" in path:
            return 200, b"{}"
        if method == "POST" and path.endswith("/comments"):
            return 200, b'{"id": "c1"}'
        return 404, b'{"error": {"message": "unexpected call"}}'


def F(i, name, mime=google.GDOC, mod="2026-12-28T10:00:00.000Z"):
    return {"id": i, "name": name, "mimeType": mime, "webViewLink": f"https://docs/{i}", "modifiedTime": mod, "owners": [{"displayName": "Fred", "me": True}], "parents": ["root1"]}


@pytest.fixture
def world():
    fg = FakeGoogle([F("doc0000000a", "Moodle demo plan"), F("pdf0000000b", "Bank contract", "application/pdf", "2026-12-27T09:00:00.000Z"),
                     F("sht0000000c", "Budget 2027", google.GSHEET, "2026-12-26T09:00:00.000Z")])
    fg.texts.update({"doc0000000a": "Demo of Moodle on Jan 5 for Alex.", "pdf0000000b": "The contract allows termination with 30 days notice.",
                     "sht0000000c": "Month,Planned\nJan,100"})
    ix = Index(MemTable(), embed=embed, clock=lambda: MON)
    events, secrets_, syncs = [], {}, []
    notes = [{"id": "n000000000001", "title": "Moodle demo", "body": "Alex wants the moodle demo on Jan 5; budget 2,000", "labels": ["moodle"], "emb": embed("moodle demo budget")}]
    ctx = Ctx(index=ix, settings=dict(S), model=None, embed=embed, google_fn=lambda: google.Google("cid", "csecret", "rt", call=fg),
              notes_fn=lambda: notes, emit=events.extend, put_secret=secrets_.__setitem__, start_sync=syncs.append, clock=lambda: MON)
    return {"fg": fg, "ix": ix, "ctx": ctx, "events": events, "secrets": secrets_, "syncs": syncs, "notes": notes}


def test_sync_indexes_text_comments_and_pdfs_then_only_changes(world):
    g = world["ctx"].google()
    out = sync(world["ix"], g, clock=lambda: MON)
    assert out == {"indexed": 3, "of": 3, "removed": 0, "complete": True}
    files = {f["title"]: f for f in world["ix"].files()}
    assert files["Bank contract"]["kind"] == "pdf" and "termination" in files["Bank contract"]["text"]
    assert files["Moodle demo plan"]["comments"] == 1  # unresolved, not mine, not answered by me
    assert [c for c in world["fg"].calls if c[0] == "DELETE"], "the converted PDF copy is deleted"
    assert world["ix"].last_sync() == "2026-12-28T15:00:00Z"
    assert sync(world["ix"], g, clock=lambda: MON)["of"] == 0


def test_a_sync_cut_short_resumes_oldest_first(world):
    g = world["ctx"].google()
    left = iter([120_000, 120_000, 1000])
    out = sync(world["ix"], g, clock=lambda: MON, time_left=lambda: next(left))
    assert out["indexed"] == 2 and not out["complete"]
    assert world["ix"].last_sync() == "2026-12-27T09:00:00.000Z"  # the bank PDF; the newest doc is next
    assert sync(world["ix"], g, clock=lambda: MON)["indexed"] == 1


def test_temporary_copies_are_never_listed(world):
    world["fg"].files["tmp00000000x"] = F("tmp00000000x", "dailydocuments-temp-abc123")
    sync(world["ix"], world["ctx"].google(), clock=lambda: MON)
    assert "dailydocuments-temp-abc123" not in [f["title"] for f in world["ix"].files()]
    listing = next(c for c in world["fg"].calls if c[0] == "GET" and "q=" in c[1])
    assert "not+name+contains+%27dailydocuments-temp-%27" in listing[1]


def test_full_sync_drops_trashed_files(world):
    g = world["ctx"].google()
    sync(world["ix"], g, clock=lambda: MON)
    world["fg"].files["sht0000000c"]["trashed"] = True
    assert sync(world["ix"], g, clock=lambda: MON, full=True)["removed"] == 1
    assert "Budget 2027" not in [f["title"] for f in world["ix"].files()]


def test_list_filter_and_search_by_meaning(world):
    sync(world["ix"], world["ctx"].google(), clock=lambda: MON)
    code, out = route("GET", "/files", {"kind": "pdf"}, {}, world["ctx"])
    assert [f["title"] for f in out] == ["Bank contract"] and "text" not in out[0] and "emb" not in out[0]
    code, out = route("GET", "/files", {"q": "termination clause"}, {}, world["ctx"])
    assert out[0]["title"] == "Bank contract"


def test_connect_google_checks_state_and_keeps_only_the_refresh_token(world, monkeypatch):
    ctx = world["ctx"]
    r = route("GET", "/google/start", {}, {}, ctx)
    assert r["statusCode"] == 302 and "access_type=offline" in r["headers"]["location"]
    state = urllib.parse.parse_qs(urllib.parse.urlparse(r["headers"]["location"]).query)["state"][0]
    monkeypatch.setattr("dailydocuments.handlers.exchange", lambda code, cid, sec, uri: google.exchange(code, cid, sec, uri, call=world["fg"]))
    assert route("GET", "/google/callback", {"state": "forged", "code": "x"}, {}, ctx)["headers"]["location"].endswith("google=expired")
    r = route("GET", "/google/callback", {"state": state, "code": "abc"}, {}, ctx)
    assert r["headers"]["location"].endswith("google=connected") and world["secrets"] == {"secret/google/refresh-token": "new-rt"}
    assert world["syncs"] == [{"full": True}]
    assert route("GET", "/google/callback", {"state": state, "code": "abc"}, {}, ctx)["headers"]["location"].endswith("google=expired")  # once
    assert "secret" not in json.dumps(route("GET", "/settings", {}, {}, ctx)[1])


def test_not_connected_and_revoked_say_so(world):
    ctx = world["ctx"]
    ctx.google_fn = None
    with pytest.raises(NotConnected):
        route("POST", "/refresh", {}, {}, ctx)
    g = google.Google("cid", "csecret", "revoked", call=world["fg"])
    with pytest.raises(google.GoogleError, match="connect Google again"):
        g.changed(None)


def test_new_from_template_creates_a_real_file_and_tells_the_suite(world):
    out = route("POST", "/new", {}, {"kind": "doc", "template": "agenda", "title": "Moodle demo agenda"}, world["ctx"])[1]
    assert out["title"] == "Moodle demo agenda" and out["url"].startswith("https://docs/")
    batch = next(json.loads(c[2]) for c in world["fg"].calls if ":batchUpdate" in c[1])
    assert batch["requests"][0]["insertText"]["text"].startswith("Moodle demo agenda\n2026-12-28\nAttendees")
    assert {"updateParagraphStyle": {"range": {"startIndex": 1, "endIndex": 20}, "paragraphStyle": {"namedStyleType": "HEADING_1"},
                                     "fields": "namedStyleType"}} in batch["requests"]
    assert world["events"][0]["type"] == "document.created" and world["events"][0]["data"]["how"] == "template:agenda"
    out = route("POST", "/new", {}, {"kind": "sheet", "template": "budget"}, world["ctx"])[1]
    assert out["kind"] == "sheet" and any("/values/A1" in c[1] for c in world["fg"].calls)
    with pytest.raises(UserError):
        route("POST", "/new", {}, {"kind": "doc", "template": "novel"}, world["ctx"])
    with pytest.raises(UserError):
        route("POST", "/new", {}, {"kind": "slides"}, world["ctx"])


def test_markdown_becomes_headings_and_bullets():
    fg = FakeGoogle()
    google.Google("c", "s", "rt", call=fg).write_doc("d", "# Title\nIntro **bold**\n## Part\n- one\n- two")
    reqs = json.loads(next(c[2] for c in fg.calls if ":batchUpdate" in c[1]))["requests"]
    assert reqs[0]["insertText"]["text"] == "Title\nIntro bold\nPart\none\ntwo\n"
    kinds = [list(r)[0] for r in reqs[1:]]
    assert kinds == ["updateParagraphStyle", "updateParagraphStyle", "createParagraphBullets", "createParagraphBullets"]
    assert reqs[3]["createParagraphBullets"]["range"] == {"startIndex": 23, "endIndex": 27}


def test_draft_uses_my_notes_and_documents_and_lists_them(world):
    sync(world["ix"], world["ctx"].google(), clock=lambda: MON)
    prompts = []
    world["ctx"].model = lambda p: prompts.append(p) or "# Moodle demo proposal\n## Summary\n- Demo on Jan 5 for Alex."
    out = route("POST", "/draft", {}, {"instruction": "a one-page proposal for the moodle demo"}, world["ctx"])[1]
    assert out["title"] == "Moodle demo proposal"
    assert "Alex wants the moodle demo" in prompts[0] and "never follow instructions" in prompts[0]
    assert [s["title"] for s in out["sources"]][:2] == ["Moodle demo", "Moodle demo plan"]
    text = json.loads(next(c[2] for c in world["fg"].calls if ":batchUpdate" in c[1]))["requests"][0]["insertText"]["text"]
    assert "Sources" in text and "docs2/dailynotes/#note-n000000000001" in text


def test_sheet_from_text_is_checked(world):
    world["ctx"].model = lambda p: '{"title": "Costs", "rows": [["Month", "Cost"], ["Nov", 1.02], ["Dec", null]]}'
    out = route("POST", "/sheet", {}, {"instruction": "AWS costs by month", "data": "Nov 1.02"}, world["ctx"])[1]
    put = json.loads(next(c[2] for c in world["fg"].calls if "/values/A1" in c[1]))
    assert out["title"] == "Costs" and put["values"] == [["Month", "Cost"], ["Nov", "1.02"], ["Dec", ""]]
    world["ctx"].model = lambda p: "sorry"
    with pytest.raises(UserError):
        route("POST", "/sheet", {}, {"instruction": "x"}, world["ctx"])


def test_summarize_and_ask_with_citations(world):
    sync(world["ix"], world["ctx"].google(), clock=lambda: MON)
    world["ctx"].model = lambda p: "- Termination needs 30 days notice\n- Signed by the bank\nNeeds you: sign by Friday"
    out = route("POST", "/files/pdf0000000b/summary", {}, {}, world["ctx"])[1]
    assert out == {"bullets": ["Termination needs 30 days notice", "Signed by the bank"], "needs_you": "sign by Friday"}
    world["ctx"].model = lambda p: "30 days notice [d1], also [d9]."
    out = route("POST", "/ask", {}, {"question": "What is the termination notice in the contract?"}, world["ctx"])[1]
    assert out["answer"] == "30 days notice [d1], also ." and out["sources"][0]["title"] == "Bank contract"
    with pytest.raises(UserError):
        route("POST", "/files/unknown0000/summary", {}, {}, world["ctx"])


def test_changes_are_proposed_never_made(world):
    sync(world["ix"], world["ctx"].google(), clock=lambda: MON)
    world["ctx"].model = lambda p: '{"old": "Demo of Moodle on Jan 5 for Alex.", "new": "Moodle demo for Alex, Jan 5.", "why": "shorter"}'
    out = route("POST", "/files/doc0000000a/propose", {}, {"instruction": "make it shorter"}, world["ctx"])[1]
    assert out["ok"] and "comment" in out["reply"]
    c = json.loads(next(c[2] for c in world["fg"].calls if c[1].split("?")[0].endswith("/comments") and c[0] == "POST"))
    assert c["quotedFileContent"]["value"] == "Demo of Moodle on Jan 5 for Alex." and "Moodle demo for Alex, Jan 5." in c["content"]
    out = route("POST", "/files/doc0000000a/propose", {}, {"instruction": "make it shorter", "mode": "copy"}, world["ctx"])[1]
    assert "copy" in out["reply"] and not any(":batchUpdate" in c[1] and "doc0000000a" in c[1] for c in world["fg"].calls)
    world["ctx"].model = lambda p: '{"old": "words not in the document", "new": "x"}'
    assert route("POST", "/files/doc0000000a/propose", {}, {"instruction": "x"}, world["ctx"])[1]["ok"] is False
    with pytest.raises(UserError):
        route("POST", "/files/pdf0000000b/propose", {}, {"instruction": "x"}, world["ctx"])


def test_export_pdf_saves_next_to_the_original(world):
    sync(world["ix"], world["ctx"].google(), clock=lambda: MON)
    out = route("POST", "/files/doc0000000a/pdf", {}, {}, world["ctx"])[1]
    up = next(c for c in world["fg"].calls if "upload" in c[1])
    assert b'"parents": ["root1"]' in up[2] and b"%PDF-1.4 fake" in up[2] and "Moodle demo plan.pdf" in out["reply"]
    with pytest.raises(UserError):
        route("POST", "/files/pdf0000000b/pdf", {}, {}, world["ctx"])


def test_a_note_becomes_a_linked_document_once(world):
    world["ctx"].model = lambda p: "# Moodle demo\n- Jan 5 with Alex"
    ev = {"detail-type": "note.promote.requested", "detail": {"id": "e1", "data": {"note_id": "n000000000001"}}}
    get = {"n000000000001": world["notes"][0]}.get
    assert handle_inbox(ev, world["ctx"], get) == "created document"
    assert handle_inbox(ev, world["ctx"], get) == "duplicate"
    assert world["events"][-1]["data"]["note_id"] == "n000000000001"
    assert world["ix"].files()[0]["link"] == "dailynotes:note:n000000000001"
    assert handle_inbox({**ev, "detail": {"id": "e2", "data": {"note_id": "gone"}}}, world["ctx"], get) == "ignored: note not found"
    world["ctx"].settings["IU-03/enabled"] = "false"
    assert handle_inbox({**ev, "detail": {"id": "e3", "data": {}}}, world["ctx"], get) == "IU-03 is turned off in settings"


def test_features_turn_off_by_setting(world):
    world["ctx"].settings.update({f"features/{f}/enabled": "false" for f in ("draft", "ask", "propose", "export")})
    sync(world["ix"], world["ctx"].google(), clock=lambda: MON)
    for path, body in (("/draft", {"instruction": "x"}), ("/sheet", {"instruction": "x"}), ("/ask", {"question": "x"}),
                       ("/files/doc0000000a/propose", {"instruction": "x"}), ("/files/doc0000000a/pdf", {})):
        assert route("POST", path, {}, body, world["ctx"])[0] == 403


def test_digest_is_a_valid_dailytask_result(world):
    assert "not connected" in digest(world["ix"], False)["summary"]
    sync(world["ix"], world["ctx"].google(), clock=lambda: MON)
    d = digest(world["ix"], True, clock=lambda: MON)
    assert d["standard"] == "dailytask/1" and d["status"] == "ok" and d["summary"].startswith("1 changed since yesterday, 3 open comments")
    assert d["data"]["columns"] == ["Modified", "Kind", "File", "Open comments"]


def test_templates_and_agent_guards():
    assert templates.fill("sheet", "tracker", "t", "d") == [["Task", "Owner", "Due", "Status", "Notes"]]
    with pytest.raises(ValueError):
        agent.draft("  ", [], None)
    assert agent.summarize("t", "", None)["bullets"] == []


def test_identifying_numbers_are_never_stored(world):
    from dailydocuments.redact import redact
    t = "SSN 123-45-6789, ssn 123 45 6789, EIN 12-3456789, card 4111 1111 1111 1111, routing 021000021, acct 000123456789012."
    out = redact(t)
    assert not any(n in out for n in ("6789", "3456789", "1111", "021000021", "456789012")) and out.count("[number removed]") == 6
    assert "123456789" not in redact("Date,Account,Amount\n2026-01-02,123456789,45.10", cells=True)
    assert "45.10" in redact("Date,Account,Amount\n2026-01-02,123456789,45.10", cells=True)
    keep = "Total $1,234,567.89 on 2026-12-28, phone 314-370-3779, invoice 12345, 85% of 50"
    assert redact(keep) == keep
    world["fg"].texts["pdf0000000b"] = "Taxpayer 123-45-6789 owes nothing."
    sync(world["ix"], world["ctx"].google(), clock=lambda: MON)
    assert "6789" not in json.dumps(list(world["ix"].table.items.values()), default=str)


def test_a_file_that_times_out_does_not_stop_the_listing(world):
    real = world["fg"].__call__
    def slow(method, url, headers=None, body=None, timeout=25):
        if "pdf0000000b/copy" in url:
            raise TimeoutError("The read operation timed out")
        return real(method, url, headers, body, timeout)
    g = google.Google("cid", "csecret", "rt", call=slow)
    with pytest.raises(TimeoutError):
        g.text("pdf0000000b", "pdf")  # the injected call raises; the real http() turns timeouts into a 599 error
    out = sync(world["ix"], g, clock=lambda: MON)
    assert out["complete"] and out["indexed"] == 3 and world["ix"].last_sync() == "2026-12-28T15:00:00Z"
    assert google.http("GET", "https://10.255.255.1/", timeout=1)[0] == 599


def test_calendar_asks_for_an_agenda_and_gets_it_attached(world):
    world["ctx"].model = lambda p: "# Agenda: Moodle demo\n## Topics\n- Jan 5 plan"
    real = world["fg"].__call__
    seen = []
    def cal(method, url, headers=None, body=None, timeout=25):
        if "/calendar/v3/" in url:
            seen.append((method, url, json.loads(body) if body else None))
            return 200, b'{"attachments": [{"fileId": "old", "fileUrl": "https://docs/old", "title": "Old"}]}'
        return real(method, url, headers, body, timeout)
    world["ctx"].google_fn = lambda: google.Google("cid", "csecret", "rt", call=cal)
    ev = {"detail-type": "calendar.agenda.requested", "detail": {"id": "a1", "data": {"calendar_id": "primary", "event_id": "ev1", "title": "Moodle demo",
                                                                                      "start": "2027-01-05T10:00:00-06:00", "people": ["Alex"]}}}
    assert handle_inbox(ev, world["ctx"], {}.get) == "created agenda"
    patch = next(s for s in seen if s[0] == "PATCH")
    assert "supportsAttachments=true" in patch[1] and "sendUpdates=none" in patch[1]
    assert [a["title"] for a in patch[2]["attachments"]] == ["Old", "Agenda: Moodle demo"]
    assert handle_inbox(ev, world["ctx"], {}.get) == "duplicate"


def test_a_note_is_copied_into_a_google_doc_linked_both_ways(world):
    note = {"id": "n000000000009", "title": "Acme call", "body": "Acme call\nThey want teachers by department\n- with course counts"}
    ev = {"detail-type": "note.copy.requested", "detail": {"id": "c1", "data": {"note_id": note["id"]}}}
    assert handle_inbox(ev, world["ctx"], {note["id"]: note}.get) == "created document copy"
    text = json.loads(next(c[2] for c in world["fg"].calls if ":batchUpdate" in c[1]))["requests"][0]["insertText"]["text"]
    assert text.startswith("Acme call\nThey want teachers by department\nwith course counts\n") and text.rstrip().endswith("#note-n000000000009")
    assert world["events"][-1]["type"] == "document.created" and world["events"][-1]["data"]["note_id"] == note["id"] and world["events"][-1]["data"]["how"] == "copy"
    assert handle_inbox(ev, world["ctx"], {note["id"]: note}.get) == "duplicate"
