"""Google Drive, Docs and Sheets through their REST APIs, with Fred's own OAuth app (Docs/007 FR-D01 to FR-D10). Standard library only.
The HTTP call is passed in, so tests use a fake Google. The agent never edits or shares an existing file: this client only lists, reads,
creates new files, adds comments and makes copies.
"""
from __future__ import annotations
import json
from dailydocuments.redact import redact
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 (a URL, not a password)
DRIVE = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
DOCS = "https://docs.googleapis.com/v1/documents"
SHEETS = "https://sheets.googleapis.com/v4/spreadsheets"
# One Google connection for the suite: Drive (DailyDocuments) and Calendar (DailyCalendar)
SCOPES = "https://www.googleapis.com/auth/drive https://www.googleapis.com/auth/calendar openid email"
GDOC, GSHEET = "application/vnd.google-apps.document", "application/vnd.google-apps.spreadsheet"
KINDS = {GDOC: "doc", GSHEET: "sheet", "application/pdf": "pdf",
         "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "word", "application/msword": "word",
         "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "excel", "application/vnd.ms-excel": "excel"}
# Files whose text Drive can't export directly: read through a temporary converted copy (deleted right after)
CONVERT = {"pdf": GDOC, "word": GDOC, "excel": GSHEET}
TEMP = "dailydocuments-temp-"  # name of those temporary copies; never listed


class GoogleError(RuntimeError):
    pass


def http(method: str, url: str, headers: dict | None = None, body: bytes | None = None, timeout: int = 25) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})  # noqa: S310 (https Google URLs only)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (TimeoutError, urllib.error.URLError, OSError):  # a slow or dropped call is an error like any other, not a crash
        return 599, b'{"error": {"message": "Google did not answer in time"}}'


def auth_url(client_id: str, redirect_uri: str, state: str) -> str:
    return AUTH_URL + "?" + urllib.parse.urlencode({"client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code", "scope": SCOPES,
                                                     "access_type": "offline", "prompt": "consent", "state": state, "include_granted_scopes": "true"})


def exchange(code: str, client_id: str, client_secret: str, redirect_uri: str, call=http) -> dict:
    """The sign-in code for tokens; Fred's refresh token is what is kept."""
    st, b = call("POST", TOKEN_URL, {"content-type": "application/x-www-form-urlencoded"}, urllib.parse.urlencode(
        {"code": code, "client_id": client_id, "client_secret": client_secret, "redirect_uri": redirect_uri, "grant_type": "authorization_code"}).encode())
    data = json.loads(b or b"{}")
    if st != 200 or "refresh_token" not in data:
        raise GoogleError(f"Google sign-in failed: {data.get('error_description') or data.get('error') or st}")
    return data


class Google:
    def __init__(self, client_id: str, client_secret: str, refresh_token: str, call=http):
        self.cid, self.secret, self.refresh, self.call = client_id, client_secret, refresh_token, call
        self._token, self._exp = "", 0.0

    def token(self) -> str:
        if self._token and time.time() < self._exp - 60:
            return self._token
        st, b = self.call("POST", TOKEN_URL, {"content-type": "application/x-www-form-urlencoded"}, urllib.parse.urlencode(
            {"client_id": self.cid, "client_secret": self.secret, "refresh_token": self.refresh, "grant_type": "refresh_token"}).encode())
        data = json.loads(b or b"{}")
        if st != 200:
            raise GoogleError("Google access was revoked or expired: connect Google again" if data.get("error") == "invalid_grant"
                              else f"Google token error {st}")
        self._token, self._exp = data["access_token"], time.time() + int(data.get("expires_in", 3600))
        return self._token

    def req(self, method: str, url: str, body=None, raw: bool = False, ctype: str = "application/json"):
        data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
        headers = {"authorization": f"Bearer {self.token()}", **({"content-type": ctype} if data is not None else {})}
        st, b = self.call(method, url, headers, data)
        if st >= 400:
            try:
                msg = json.loads(b)["error"]["message"]
            except Exception:  # noqa: BLE001
                msg = b[:200].decode(errors="replace")
            raise GoogleError(f"Google {st}: {msg}")
        return b if raw else (json.loads(b) if b else {})

    # ---------- reading ----------
    def changed(self, since: str | None, limit: int = 200) -> list[dict]:
        """Docs, Sheets, PDFs, Word and Excel files changed since an RFC 3339 time (all recent ones if None), newest first."""
        types = " or ".join(f"mimeType='{m}'" for m in KINDS)
        q = f"trashed=false and not name contains '{TEMP}' and ({types})" + (f" and modifiedTime > '{since}'" if since else "")
        out, page = [], None
        while len(out) < limit:
            params = {"q": q, "orderBy": "modifiedTime desc", "pageSize": "100", "spaces": "drive",
                      "fields": "nextPageToken,files(id,name,mimeType,webViewLink,modifiedTime,owners(displayName,me),parents)"}
            if page:
                params["pageToken"] = page
            r = self.req("GET", f"{DRIVE}/files?{urllib.parse.urlencode(params)}")
            out += r.get("files", [])
            page = r.get("nextPageToken")
            if not page:
                break
        return out[:limit]

    def trashed_ids(self, ids: list[str]) -> set[str]:
        gone = set()
        for i in ids:
            try:
                if self.req("GET", f"{DRIVE}/files/{i}?fields=trashed").get("trashed"):
                    gone.add(i)
            except GoogleError:
                gone.add(i)
        return gone

    def text(self, file_id: str, kind: str, limit: int = 20_000) -> str:
        """Plain text of a file. PDFs and Office files go through a converted copy that is deleted right after."""
        if kind == "doc":
            return redact(self.req("GET", f"{DRIVE}/files/{file_id}/export?mimeType=text/plain", raw=True).decode(errors="replace")[:limit])
        if kind == "sheet":
            return redact(self.req("GET", f"{DRIVE}/files/{file_id}/export?mimeType=text/csv", raw=True).decode(errors="replace")[:limit], cells=True)
        if kind not in CONVERT:
            return ""
        tmp = self.req("POST", f"{DRIVE}/files/{file_id}/copy?fields=id", {"name": f"{TEMP}{secrets.token_hex(3)}", "mimeType": CONVERT[kind]})
        try:
            return self.text(tmp["id"], "doc" if CONVERT[kind] == GDOC else "sheet", limit)
        finally:
            try:
                self.req("DELETE", f"{DRIVE}/files/{tmp['id']}", raw=True)
            except GoogleError:  # if Google is slow, put it in the Trash instead (it empties itself after 30 days)
                self.req("PATCH", f"{DRIVE}/files/{tmp['id']}", {"trashed": True})

    def open_comments(self, file_id: str) -> int:
        """Unresolved comments by someone else that Fred has not answered."""
        r = self.req("GET", f"{DRIVE}/files/{file_id}/comments?fields=comments(resolved,author(me),replies(author(me)))&pageSize=100")
        return sum(1 for c in r.get("comments", []) if not c.get("resolved") and not (c.get("author") or {}).get("me")
                   and not any((x.get("author") or {}).get("me") for x in c.get("replies", [])))

    # ---------- creating (new files, comments and copies only) ----------
    def create(self, kind: str, title: str) -> dict:
        mime = {"doc": GDOC, "sheet": GSHEET}[kind]
        return self.req("POST", f"{DRIVE}/files?fields=id,name,mimeType,webViewLink,modifiedTime", {"name": title[:200], "mimeType": mime})

    def write_doc(self, doc_id: str, markdown: str) -> None:
        """Simple Markdown into an empty Doc: # and ## headings, - bullets, plain paragraphs."""
        reqs, styles, text, idx = [], [], "", 1
        for line in markdown.strip().splitlines():
            style, bullet, body = "NORMAL_TEXT", False, line.rstrip()
            if body.startswith("## "):
                style, body = "HEADING_2", body[3:]
            elif body.startswith("# "):
                style, body = "HEADING_1", body[2:]
            elif body.lstrip().startswith(("- ", "* ")):
                bullet, body = True, body.lstrip()[2:]
            body = body.replace("**", "")
            start, end = idx, idx + len(body) + 1
            text += body + "\n"
            styles.append((start, end, style, bullet))
            idx = end
        if not text:
            return
        reqs.append({"insertText": {"location": {"index": 1}, "text": text}})
        for start, end, style, bullet in styles:
            if style != "NORMAL_TEXT":
                reqs.append({"updateParagraphStyle": {"range": {"startIndex": start, "endIndex": end}, "paragraphStyle": {"namedStyleType": style},
                                                      "fields": "namedStyleType"}})
            if bullet:
                reqs.append({"createParagraphBullets": {"range": {"startIndex": start, "endIndex": end}, "bulletPreset": "BULLET_DISC_CIRCLE_SQUARE"}})
        self.req("POST", f"{DOCS}/{doc_id}:batchUpdate", {"requests": reqs})

    def write_sheet(self, sheet_id: str, rows: list[list]) -> None:
        if rows:
            self.req("PUT", f"{SHEETS}/{sheet_id}/values/A1?valueInputOption=USER_ENTERED", {"values": rows})

    def comment(self, file_id: str, content: str, quote: str = "") -> dict:
        body = {"content": content[:4000], **({"quotedFileContent": {"mimeType": "text/plain", "value": quote[:1000]}} if quote else {})}
        return self.req("POST", f"{DRIVE}/files/{file_id}/comments?fields=id", body)

    def copy_with_change(self, file_id: str, title: str, old: str, new: str) -> dict:
        c = self.req("POST", f"{DRIVE}/files/{file_id}/copy?fields=id,name,mimeType,webViewLink,modifiedTime", {"name": f"{title} (proposed change)"[:200]})
        r = self.req("POST", f"{DOCS}/{c['id']}:batchUpdate", {"requests": [{"replaceAllText": {"containsText": {"text": old, "matchCase": True}, "replaceText": new}}]})
        changed = sum(x.get("replaceAllText", {}).get("occurrencesChanged", 0) for x in r.get("replies", []))
        return {**c, "changed": changed}

    def attach_to_event(self, calendar_id: str, event_id: str, f: dict) -> None:
        """Add a Drive file to a calendar event's attachments (the agenda DailyCalendar asked for)."""
        base = f"https://www.googleapis.com/calendar/v3/calendars/{urllib.parse.quote(calendar_id, safe='')}/events/{urllib.parse.quote(event_id, safe='')}"
        ev = self.req("GET", f"{base}?fields=attachments")
        att = [a for a in ev.get("attachments", []) if a.get("fileId") != f["id"]] + [{"fileUrl": f["webViewLink"], "title": f.get("name", "Agenda"), "fileId": f["id"]}]
        self.req("PATCH", f"{base}?supportsAttachments=true&sendUpdates=none", {"attachments": att[:25]})

    def export_pdf(self, file_id: str, title: str, parents: list[str] | None) -> dict:
        pdf = self.req("GET", f"{DRIVE}/files/{file_id}/export?mimeType=application/pdf", raw=True)
        boundary = f"dd{secrets.token_hex(8)}"
        meta = {"name": f"{title}.pdf"[:200], "mimeType": "application/pdf", **({"parents": parents[:1]} if parents else {})}
        body = (f"--{boundary}\r\ncontent-type: application/json; charset=UTF-8\r\n\r\n{json.dumps(meta)}\r\n"
                f"--{boundary}\r\ncontent-type: application/pdf\r\n\r\n").encode() + pdf + f"\r\n--{boundary}--".encode()
        return self.req("POST", f"{UPLOAD}?uploadType=multipart&fields=id,name,mimeType,webViewLink,modifiedTime", body, ctype=f"multipart/related; boundary={boundary}")
