"""The Finder's index in one DynamoDB table (Docs/008-data-model.html): links, titles, a little text and a search vector, never the files.
Keys: PK USER#fred, SK FILE#<provider>#<id>; SYNC#<provider> for the last sync; STATE#<random> for the Google callback; INBOX#<event id>.
"""
from __future__ import annotations
import secrets
from dailydocuments.redact import redact
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
TEXT_KEEP = 6000


def now_iso(clock=None) -> str:
    return (clock() if clock else datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")


def public(item: dict) -> dict:
    return {k: v for k, v in item.items() if k not in ("PK", "SK", "emb", "ttl", "text")}


@dataclass
class Index:
    table: Any
    user: str = "fred"
    embed: Any = None
    clock: Any = None

    @property
    def pk(self) -> str:
        return f"USER#{self.user}"

    def put_file(self, provider: str, f: dict, kind: str, text: str = "", comments: int = 0, link: str | None = None) -> dict:
        text = redact(text or "", cells=kind in ("sheet", "excel"))
        old = self.get(provider, f["id"]) or {}
        item = {"PK": self.pk, "SK": f"FILE#{provider}#{f['id']}", "provider": provider, "id": f["id"], "kind": kind, "title": f.get("name", "")[:300],
                "url": f.get("webViewLink", ""), "modified": f.get("modifiedTime", ""), "owner": ((f.get("owners") or [{}])[0]).get("displayName", ""),
                "mine": bool(((f.get("owners") or [{}])[0]).get("me", True)), "parents": f.get("parents") or [],
                "comments": int(comments), "text": text[:TEXT_KEEP], "link": link or old.get("link"), "indexed": now_iso(self.clock)}
        if self.embed and (text or item["title"]):
            item["emb"] = self.embed(f"{item['title']}\n{text[:TEXT_KEEP]}")
        self.table.put(item)
        return item

    def get(self, provider: str, file_id: str) -> dict | None:
        return self.table.get(self.pk, f"FILE#{provider}#{file_id}")

    def remove(self, provider: str, file_id: str) -> None:
        self.table.delete(self.pk, f"FILE#{provider}#{file_id}")

    def files(self, kind: str | None = None) -> list[dict]:
        out = [i for i in self.table.query(self.pk, "FILE#") if not kind or i.get("kind") == kind]
        return sorted(out, key=lambda i: i.get("modified", ""), reverse=True)

    def last_sync(self, provider: str = "google") -> str | None:
        s = self.table.get(self.pk, f"SYNC#{provider}")
        return s.get("at") if s else None

    def set_sync(self, at: str, provider: str = "google", count: int = 0) -> None:
        self.table.put({"PK": self.pk, "SK": f"SYNC#{provider}", "at": at, "count": count})

    def clear(self) -> int:
        items = self.table.query(self.pk)
        for i in items:
            self.table.delete(i["PK"], i["SK"])
        return len(items)

    # ---------- one-time values ----------
    def new_state(self, minutes: int = 10) -> str:
        s = secrets.token_urlsafe(24)
        gone = (self.clock() if self.clock else datetime.now(UTC)) + timedelta(minutes=minutes)
        self.table.put({"PK": f"STATE#{s}", "SK": "META", "ttl": int(gone.timestamp())})
        return s

    def take_state(self, s: str) -> bool:
        if not s or len(s) > 100:
            return False
        item = self.table.get(f"STATE#{s}", "META")
        if not item or item.get("ttl", 0) < (self.clock() if self.clock else datetime.now(UTC)).timestamp():
            return False
        self.table.delete(f"STATE#{s}", "META")
        return True

    def seen_event(self, event_id: str, days: int = 7) -> bool:
        gone = (self.clock() if self.clock else datetime.now(UTC)) + timedelta(days=days)
        return not self.table.put({"PK": f"INBOX#{event_id}", "SK": "META", "ttl": int(gone.timestamp())}, if_absent=True)
