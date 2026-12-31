"""Lambda entry points: the API (behind the website's sign-in), the sync (hourly, and on Refresh), the inbox (a note becomes a document),
and the morning digest (a dailytask/1 task). The logic is in plain functions that take their dependencies, so tests run them directly.
"""
from __future__ import annotations
import base64
import hmac
import json
import os
import re
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from dailydocuments import agent, templates
from dailydocuments.google import KINDS, Google, GoogleError, auth_url, exchange
from dailydocuments.store import Index, now_iso, public
try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("America/Chicago")
except Exception:  # noqa: BLE001
    from datetime import timezone
    TZ = timezone(timedelta(hours=-6))
API_PREFIX = "/docs2/dailydocuments/api"
SITE = "https://ffjconsultingllc.com"
REDIRECT_URI = f"{SITE}{API_PREFIX}/google/callback"
APP = "/docs2/dailydocuments/"
FILE_RE = re.compile(r"/files/([A-Za-z0-9_-]{10,100})/(summary|propose|pdf)")


class UserError(ValueError):
    pass


class NotConnected(UserError):
    def __init__(self):
        super().__init__("Google is not connected yet: click Connect Google")


def resp(status: int, body) -> dict:
    return {"statusCode": status, "headers": {"content-type": "application/json", "cache-control": "no-store"}, "body": json.dumps(body, default=str)}


def redirect(url: str) -> dict:
    return {"statusCode": 302, "headers": {"location": url, "cache-control": "no-store"}, "body": ""}


def on(s: dict, name: str) -> bool:
    return str(s.get(f"features/{name}/enabled", "true")) == "true"


@dataclass
class Ctx:
    index: Index
    settings: dict
    model: Any = None
    embed: Any = None
    google_fn: Any = None           # () -> Google, or raises NotConnected
    notes_fn: Any = None            # () -> DailyNotes notes (read only)
    emit: Any = None                # list of events -> None
    put_secret: Any = None          # (key, value or None) -> None
    start_sync: Any = None          # (payload) -> None, runs the sync Lambda in the background
    clock: Any = None
    created: list = field(default_factory=list)

    def google(self) -> Google:
        if not self.google_fn:
            raise NotConnected()
        return self.google_fn()

    def today(self) -> str:
        return (self.clock() if self.clock else datetime.now(UTC)).astimezone(TZ).date().isoformat()


def event(kind: str, data: dict, subject: str, clock=None) -> dict:
    return {"spec": "daily-event/1", "source": "dailydocuments", "type": kind, "id": f"evt-{secrets.token_hex(8)}", "time": now_iso(clock),
            "user": "fred", "origin": "suite", "subject": subject, "data": data}


def made(ctx: Ctx, f: dict, kind: str, text: str, note_id: str | None = None, how: str = "") -> dict:
    """A file DailyDocuments created: index it, tell the suite, return it for the page."""
    item = ctx.index.put_file("google", f, kind, text, link=f"dailynotes:note:{note_id}" if note_id else None)
    if ctx.emit:
        ctx.emit([event("document.created", {"file_id": f["id"], "title": item["title"], "url": item["url"], "kind": kind, "note_id": note_id, "how": how},
                        f"dailydocuments:file:google/{f['id']}", ctx.clock)])
    return public(item)


def sources_for(ctx: Ctx, query: str, k_notes: int = 5, k_docs: int = 3) -> list[dict]:
    """Fred's own material for a draft: the closest notes and documents."""
    vec = agent.unpack(ctx.embed(query)) if ctx.embed else None
    notes = [n for n in (ctx.notes_fn() if ctx.notes_fn else []) if not n.get("deleted_at")]
    out = [{**n, "url": f"{SITE}/docs2/dailynotes/#note-{n['id']}"} for _, n in agent.rank(vec, query, notes, k=k_notes, floor=0.35)]
    return out + [d for _, d in agent.rank(vec, query, ctx.index.files(), k=k_docs, floor=0.35)]


def new_file(ctx: Ctx, kind: str, template: str, title: str) -> dict:
    if kind not in ("doc", "sheet"):
        raise UserError("kind must be doc or sheet")
    title = title.strip() or ("Untitled document" if kind == "doc" else "Untitled sheet")
    try:
        content = templates.fill(kind, template or "blank", title, ctx.today())
    except ValueError as exc:
        raise UserError(str(exc)) from exc
    g = ctx.google()
    f = g.create(kind, title)
    if kind == "doc":
        g.write_doc(f["id"], content)
        return made(ctx, f, kind, content, how=f"template:{template or 'blank'}")
    g.write_sheet(f["id"], content)
    return made(ctx, f, kind, "\n".join(",".join(r) for r in content), how=f"template:{template or 'blank'}")


def draft_doc(ctx: Ctx, instruction: str, note: dict | None = None) -> dict:
    srcs = ([{**note, "url": f"{SITE}/docs2/dailynotes/#note-{note['id']}"}] if note else []) + sources_for(ctx, instruction)
    seen, uniq = set(), []
    for s in srcs:
        if s.get("id") not in seen:
            seen.add(s.get("id"))
            uniq.append(s)
    md = agent.draft(instruction, uniq[:8], ctx.model)
    title = (md.splitlines()[0].lstrip("# ").strip() or instruction[:80])[:200]
    g = ctx.google()
    f = g.create("doc", title)
    g.write_doc(f["id"], md)
    out = made(ctx, f, "doc", md, note["id"] if note else None, how="draft")
    return {**out, "sources": [{"title": s.get("title") or "(untitled)", "url": s.get("url", "")} for s in uniq[:8]]}


def route(method: str, path: str, query: dict, body: dict, ctx: Ctx) -> tuple[int, object] | dict:  # noqa: C901
    """Every API call. Paths are relative to /docs2/dailydocuments/api. A dict return is a full response (redirects)."""
    s, ix = ctx.settings, ctx.index
    if method == "GET" and path == "/status":
        return 200, {"connected": bool(s.get("secret/google/refresh-token")), "setup": bool(s.get("google/client-id") and s.get("secret/google/client-secret")),
                     "last_sync": ix.last_sync(), "files": len(ix.files()), "templates": {"doc": list(templates.DOCS), "sheet": list(templates.SHEETS)}}
    if method == "GET" and path == "/google/start":
        if not (s.get("google/client-id") and s.get("secret/google/client-secret")):
            raise UserError("Google is not set up yet: run scripts/google-setup.py (card 056)")
        return redirect(auth_url(s["google/client-id"], REDIRECT_URI, ix.new_state()))
    if method == "GET" and path == "/google/callback":
        if query.get("error"):
            return redirect(f"{APP}?google=cancelled")
        if not ix.take_state(str(query.get("state", ""))):
            return redirect(f"{APP}?google=expired")
        tok = exchange(str(query.get("code", "")), s["google/client-id"], s["secret/google/client-secret"], REDIRECT_URI)
        ctx.put_secret("secret/google/refresh-token", tok["refresh_token"])
        if ctx.start_sync:
            ctx.start_sync({"full": True})
        return redirect(f"{APP}?google=connected")
    if method == "POST" and path == "/disconnect":
        ctx.put_secret("secret/google/refresh-token", None)
        return 200, {"removed": ix.clear(), "reply": "Google disconnected. Your files in Google are untouched."}
    if method == "POST" and path == "/refresh":
        ctx.google()  # fails early if not connected
        ctx.start_sync({})
        return 200, {"reply": "Refreshing; new files appear within a minute."}
    if method == "GET" and path == "/files":
        kind = query.get("kind") or None
        q = str(query.get("q", "")).strip()
        if not q:
            return 200, [public(f) for f in ix.files(kind)][:300]
        vec = agent.unpack(ctx.embed(q)) if ctx.embed else None
        return 200, [{"score": round(sc, 3), **public(f)} for sc, f in agent.rank(vec, q, ix.files(kind), k=30)]
    if method == "POST" and path == "/new":
        return 201, new_file(ctx, str(body.get("kind", "doc")), str(body.get("template", "blank")), str(body.get("title", "")))
    if method == "POST" and path == "/draft":
        if not on(s, "draft"):
            return 403, {"error": "drafting is turned off in settings"}
        return 201, draft_doc(ctx, str(body.get("instruction", "")))
    if method == "POST" and path == "/sheet":
        if not on(s, "draft"):
            return 403, {"error": "drafting is turned off in settings"}
        try:
            t = agent.table(str(body.get("instruction", "")), str(body.get("data", "")), ctx.model)
        except ValueError as exc:
            raise UserError(str(exc)) from exc
        g = ctx.google()
        f = g.create("sheet", t["title"])
        g.write_sheet(f["id"], t["rows"])
        return 201, made(ctx, f, "sheet", "\n".join(",".join(r) for r in t["rows"]), how="sheet-from-text")
    if method == "POST" and path == "/ask":
        if not on(s, "ask"):
            return 403, {"error": "ask is turned off in settings"}
        q = str(body.get("question", "")).strip()
        if not q:
            raise UserError("ask a question")
        pool = [f for f in ix.files() if not body.get("file_id") or f["id"] == body.get("file_id")]
        vec = agent.unpack(ctx.embed(q)) if ctx.embed else None
        return 200, agent.answer(q, agent.rank(vec, q, pool, k=6, floor=0.0 if body.get("file_id") else 0.2), ctx.model)
    m = FILE_RE.fullmatch(path)
    if m and method == "POST":
        f = ix.get("google", m.group(1))
        if not f:
            raise UserError("no such file in the list; try Refresh")
        g = ctx.google()
        if m.group(2) == "summary":
            return 200, agent.summarize(f["title"], g.text(f["id"], f["kind"]), ctx.model)
        if m.group(2) == "propose":
            if not on(s, "propose"):
                return 403, {"error": "proposals are turned off in settings"}
            if f["kind"] != "doc":
                raise UserError("changes can be proposed on Google Docs only")
            p = agent.propose(str(body.get("instruction", "")), g.text(f["id"], "doc"), ctx.model)
            if not p["ok"]:
                return 200, p
            if body.get("mode") == "copy":
                c = g.copy_with_change(f["id"], f["title"], p["old"], p["new"])
                made(ctx, c, "doc", "", how="proposed-copy")
                return 200, {**p, "url": c["webViewLink"], "reply": f"Made a copy with the change: {c['name']}. Your original is unchanged."}
            g.comment(f["id"], f"Proposed by DailyDocuments ({p['why']}):\n\nReplace with:\n{p['new']}", quote=p["old"])
            return 200, {**p, "url": f["url"], "reply": "Added a comment with the proposed wording. Your text is unchanged."}
        if not on(s, "export"):
            return 403, {"error": "export is turned off in settings"}
        if f["kind"] not in ("doc", "sheet"):
            raise UserError("only Google Docs and Sheets can be exported to PDF")
        pdf = g.export_pdf(f["id"], f["title"], f.get("parents"))
        made(ctx, pdf, "pdf", "", how="export")
        return 200, {"url": pdf["webViewLink"], "reply": f"Saved {pdf['name']} next to the original in Drive."}
    if method == "GET" and path == "/summary":
        return 200, summary(ix, ctx.clock)
    if method == "GET" and path == "/settings":
        return 200, {k: v for k, v in s.items() if not k.startswith("secret")}
    return 404, {"error": "not found"}


def summary(ix: Index, clock=None) -> dict:
    since = ((clock() if clock else datetime.now(UTC)) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
    files = ix.files()
    return {"changed_today": sum(1 for f in files if f.get("modified", "") >= since), "comments": sum(int(f.get("comments") or 0) for f in files),
            "files": len(files), "last_sync": ix.last_sync()}


# ---------- Sync: Drive to the index ----------
def sync(ix: Index, g: Google, clock=None, full: bool = False, time_left=None, limit: int = 5000) -> dict:
    """Index files changed since the last sync, oldest first, so a run cut short resumes where it stopped. full=True also drops trashed files."""
    started = now_iso(clock)
    since = ix.last_sync() or None
    files = list(reversed(g.changed(since, limit=limit)))
    done, last = 0, since
    for f in files:
        if time_left and time_left() < 60_000:
            break
        if f.get("name", "").startswith("dailydocuments-temp-"):
            continue
        kind = KINDS.get(f.get("mimeType", ""), "other")
        try:
            text = g.text(f["id"], kind, limit=6000)
        except Exception:  # noqa: BLE001 - an unreadable file (encrypted PDF, image) is listed without text
            text = ""
        try:
            comments = g.open_comments(f["id"])
        except Exception:  # noqa: BLE001
            comments = 0
        ix.put_file("google", f, kind, text, comments)
        done, last = done + 1, f.get("modifiedTime", last)
        if done % 10 == 0:  # save progress, so a run that is stopped resumes here
            ix.set_sync(last, count=done)
    removed = 0
    if full:
        for gone in g.trashed_ids([i["id"] for i in ix.files()]):
            ix.remove("google", gone)
            removed += 1
    complete = done == len(files)
    # Complete: next time start from when this run began. Cut short: resume after the last file indexed (oldest first).
    ix.set_sync(started if complete else (last or ""), count=len(ix.files()))
    return {"indexed": done, "of": len(files), "removed": removed, "complete": complete}


# ---------- Inbox: a note becomes a drafted document (IU-03) ----------
def handle_inbox(ev: dict, ctx: Ctx, get_note) -> str:
    detail = ev.get("detail") or {}
    event_id = detail.get("id") or ev.get("id")
    if not event_id:
        return "ignored: no id"
    if ev.get("detail-type") == "note.copy.requested":  # Fred's ":doc" in ClientRequest: the same content as the note, linked both ways
        if ctx.index.seen_event(event_id):
            return "duplicate"
        note = get_note((detail.get("data") or {}).get("note_id", ""))
        if not note or note.get("deleted_at"):
            return "ignored: note not found"
        title = str(note.get("title") or "Note")[:200]
        body = str(note.get("body") or "").strip()
        if body.splitlines()[:1] == [title]:
            body = "\n".join(body.splitlines()[1:]).strip()
        link = f"{SITE}/docs2/dailynotes/#note-{note['id']}"
        content = f"# {title}\n{body}\n\nFrom DailyNotes: {link}"
        g = ctx.google()
        f = g.create("doc", title)
        g.write_doc(f["id"], content)
        made(ctx, f, "doc", content, note["id"], how="copy")  # document.created carries the note ID: DailyNotes adds the Document link
        return "created document copy"
    if ev.get("detail-type") == "calendar.agenda.requested":  # IU-11/IU-20: DailyCalendar's Make agenda
        if ctx.index.seen_event(event_id):
            return "duplicate"
        d = detail.get("data") or {}
        people = ", ".join(d.get("people") or []) or "the attendees"
        out = draft_doc(ctx, f"An agenda for the meeting \"{d.get('title', 'meeting')}\" on {str(d.get('start', ''))[:16].replace('T', ' ')} with {people}. "
                             "Use the agenda shape: attendees, goals, topics, decisions needed; add open items from the sources.")
        ctx.google().attach_to_event(str(d.get("calendar_id", "primary")), str(d.get("event_id", "")), {"id": out["id"], "webViewLink": out["url"], "name": out["title"]})
        return "created agenda"
    if ev.get("detail-type") != "note.promote.requested":
        return "ignored"
    if str((ctx.settings or {}).get("IU-03/enabled", "true")) != "true":
        return "IU-03 is turned off in settings"
    if ctx.index.seen_event(event_id):
        return "duplicate"
    note = get_note((detail.get("data") or {}).get("note_id", ""))
    if not note or note.get("deleted_at"):
        return "ignored: note not found"
    draft_doc(ctx, f"Turn this note into a clear document: {note.get('title') or 'note'}", note=note)
    return "created document"


# ---------- Morning digest: a dailytask/1 task ----------
def digest(ix: Index, connected: bool, clock=None) -> dict:
    if not connected:
        return {"standard": "dailytask/1", "status": "ok", "summary": "Google not connected yet (Connect Google in DailyDocuments)", "widget": "text",
                "data": {"text": "Connect Google in DailyDocuments to see your documents here."},
                "links": [{"title": "Open DailyDocuments", "url": f"{SITE}{APP}"}]}
    sm = summary(ix, clock)
    since = ((clock() if clock else datetime.now(UTC)) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
    rows = [[f["modified"][:16].replace("T", " "), f["kind"], f["title"], int(f.get("comments") or 0)]
            for f in ix.files() if f.get("modified", "") >= since or int(f.get("comments") or 0)][:25]
    text = f"{sm['changed_today']} changed since yesterday, {sm['comments']} open comment{'s' if sm['comments'] != 1 else ''} from others, {sm['files']} files"
    return {"standard": "dailytask/1", "status": "ok", "summary": text[:200], "widget": "table",
            "data": {"columns": ["Modified", "Kind", "File", "Open comments"], "rows": rows},
            "links": [{"title": "Open DailyDocuments", "url": f"{SITE}{APP}"}]}


# ---------- Lambda wiring ----------
def _ctx(load_google: bool = True) -> Ctx:
    from dailydocuments import aws
    s = aws.settings()
    embed = aws.bedrock_embed(s["agent/embed-model"])
    ix = Index(aws.DynamoTable(os.environ["TABLE_NAME"]), embed=embed)

    def google():
        if not s.get("secret/google/refresh-token"):
            raise NotConnected()
        return Google(s["google/client-id"], s["secret/google/client-secret"], s["secret/google/refresh-token"])

    def notes():
        return [n for n in aws.DynamoTable(os.environ["NOTES_TABLE"]).query("USER#fred", "NOTE#")]

    return Ctx(index=ix, settings=s, model=aws.bedrock_model(s["agent/model"]), embed=embed, google_fn=google, notes_fn=notes, emit=aws.put_events,
               put_secret=aws.put_secret, start_sync=lambda p: aws.invoke_async(os.environ["SYNC_FUNCTION"], p))


def api_handler(event, context):
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    if not hmac.compare_digest(headers.get("x-origin-secret", ""), os.environ["ORIGIN_SECRET"]):
        return resp(403, {"error": "forbidden"})
    method = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    raw = event.get("rawPath", "")
    path = raw[len(API_PREFIX):] if raw.startswith(API_PREFIX) else raw
    body = event.get("body") or ""
    if event.get("isBase64Encoded") and body:
        body = base64.b64decode(body).decode()
    try:
        data = json.loads(body) if body else {}
        if not isinstance(data, dict):
            raise UserError("send a JSON object")
        out = route(method, path, event.get("queryStringParameters") or {}, data, _ctx())
        return out if isinstance(out, dict) else resp(*out)
    except (UserError, ValueError) as exc:
        return resp(400, {"error": str(exc)[:300]})
    except GoogleError as exc:
        return resp(502, {"error": str(exc)[:300]})


def sync_handler(event, context):
    ctx = _ctx()
    try:
        g = ctx.google()
    except NotConnected:
        return {"skipped": "Google not connected"}
    left = context.get_remaining_time_in_millis if context else None
    return sync(ctx.index, g, full=bool((event or {}).get("full")), time_left=left)


def inbox_handler(event, context):
    from dailydocuments import aws
    ctx = _ctx()
    ctx.settings = {**ctx.settings, **aws.settings(prefix="/daily/suite/integrations/")}
    notes = aws.DynamoTable(os.environ["NOTES_TABLE"])
    try:
        return handle_inbox(event, ctx, lambda nid: notes.get("USER#fred", f"NOTE#{nid}") if re.fullmatch(r"n[0-9a-f]{12}", str(nid)) else None)
    except NotConnected:
        return "Google not connected: the note was not turned into a document"


def digest_handler(event, context):
    from dailydocuments import aws
    if not (isinstance(event, dict) and event.get("standard") == "dailytask/1"):
        return {"error": "this Lambda answers dailytask/1 events only"}
    s = aws.settings()
    return digest(Index(aws.DynamoTable(os.environ["TABLE_NAME"])), bool(s.get("secret/google/refresh-token")))
