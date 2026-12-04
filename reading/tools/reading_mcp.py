#!/usr/bin/env python3
"""Reading library tools for Loam agents: lightweight pure-stdlib stdio MCP server
(JSON-RPC 2.0, newline-delimited, threaded tool dispatch, ~7 MB PSS at rest).

Calls the Reading plugin server on loopback (`LOAM_PLUGIN_URL`), which
transparently wakes it if asleep. Never imports heavy dependencies.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.request
from urllib.parse import quote, urlencode

PROTOCOL = "2025-06-18"
URL = (os.environ.get("LOAM_PLUGIN_URL") or "").rstrip("/")
AGENT = os.environ.get("LOAM_AGENT") or os.environ.get("LOAM_LANE") or "agent"

_OUT_LOCK = threading.Lock()

BOOK_REF = {
    "type": "string",
    "description": "Book ID, filename, or unique title substring (from reading_list).",
}

TOOLS = [
    {
        "name": "reading_list",
        "description": "List books in the owner's reading library folder with status, author, progress, mark/spoken-note counts, and note path.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["all", "reading", "want_to_read", "finished"],
                    "description": "Optional status filter (default: all).",
                },
                "query": {
                    "type": "string",
                    "description": "Optional title/author substring filter.",
                },
                "rescan": {
                    "type": "boolean",
                    "description": "Rescan the library folder on disk first (default false).",
                },
            },
        },
    },
    {
        "name": "reading_search",
        "description": "Search across the book library, book notes/marks/spoken notes, and optionally parsed book passages.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search phrase."},
                "search_text": {
                    "type": "boolean",
                    "description": "Also search parsed book passages (default false).",
                },
                "limit": {"type": "integer", "description": "Maximum results per category (default 20)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "reading_book",
        "description": "Get details for one book: title, author, status, reading place, chapter list (table of contents), note path, and mark counts.",
        "inputSchema": {
            "type": "object",
            "properties": {"book": BOOK_REF},
            "required": ["book"],
        },
    },
    {
        "name": "reading_read",
        "description": "Read a book's text or find a passage, returning paragraphs with stable para_id and sentence sent_id values.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "book": BOOK_REF,
                "chapter": {
                    "type": "string",
                    "description": "0-based chapter index or title substring (from reading_book).",
                },
                "para_id": {
                    "type": "string",
                    "description": "Read around a specific paragraph ID.",
                },
                "query": {
                    "type": "string",
                    "description": "Search for a passage inside this book.",
                },
                "offset": {"type": "integer", "description": "Paragraph offset for paging (default 0)."},
                "limit": {"type": "integer", "description": "Max paragraphs to return (default 25, max 100)."},
            },
            "required": ["book"],
        },
    },
    {
        "name": "reading_read_note",
        "description": "Read a book's vault note (<Title> — notes.md beside the book in the library folder) including all marks and spoken notes in book order.",
        "inputSchema": {
            "type": "object",
            "properties": {"book": BOOK_REF},
            "required": ["book"],
        },
    },
    {
        "name": "reading_add_note",
        "description": "Add a highlight/mark or note to a book's vault note. Pass sent_id or para_id to anchor it in book order, or omit both to append a general note.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "book": BOOK_REF,
                "note": {"type": "string", "description": "The note or comment text to record."},
                "sent_id": {"type": "string", "description": "Optional sentence ID to anchor this mark/note."},
                "para_id": {"type": "string", "description": "Optional paragraph ID to anchor this mark/note."},
                "scope": {
                    "type": "integer",
                    "enum": [1, 2, 3],
                    "description": "Mark scope when anchored: 1=sentence, 2=+previous sentence, 3=whole paragraph.",
                },
                "color": {
                    "type": "string",
                    "enum": ["rust", "yellow", "green", "blue", "pink"],
                    "description": "Optional recorded highlight color.",
                },
            },
            "required": ["book"],
        },
    },
    {
        "name": "reading_set_status",
        "description": "Change a book's reading status (want_to_read, reading, or finished).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "book": BOOK_REF,
                "status": {
                    "type": "string",
                    "enum": ["want_to_read", "reading", "finished"],
                },
            },
            "required": ["book", "status"],
        },
    },
    {
        "name": "reading_add_book",
        "description": "Add an EPUB or PDF file from a local path on the server into the owner's library folder as want_to_read (copies the file; never alters existing library files).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Absolute path to an .epub or .pdf file to copy into the library folder.",
                },
            },
            "required": ["path"],
        },
    },
]


class ToolError(Exception):
    pass


def _call(method: str, route: str, query: dict | None = None, body: dict | None = None) -> dict:
    if not URL:
        raise ToolError("Reading server address is not set (LOAM_PLUGIN_URL missing). Is the Reading plugin enabled?")
    qs = ("?" + urlencode({k: v for k, v in (query or {}).items() if v is not None and v != ""})) if query else ""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        URL + route + qs,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", "X-Loam-Agent": AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as res:
            return json.loads(res.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        msg = None
        try:
            msg = json.loads(exc.read().decode("utf-8")).get("error")
        except Exception:
            pass
        raise ToolError(msg or f"Reading server answered HTTP {exc.code}.") from None
    except (urllib.error.URLError, OSError) as exc:
        raise ToolError(f"Reading server could not be reached ({exc}).") from None


def _run_tool(name: str, args: dict) -> str:
    if name == "reading_list":
        q = {}
        if args.get("status") and args["status"] != "all":
            q["status"] = str(args["status"])
        if args.get("query"):
            q["q"] = str(args["query"])
        if args.get("rescan"):
            q["rescan"] = "1"
        got = _call("GET", "/api/books", query=q)
        books = got.get("books") or []
        folder_path = (got.get("library_folder") or {}).get("path") or ""
        folder_suffix = f" · {folder_path}" if folder_path else ""
        if not books:
            return f"No matching books found in the library{f' ({folder_path})' if folder_path else ''}."
        lines = [f"Library ({len(books)} {'book' if len(books) == 1 else 'books'}{folder_suffix}):"]
        for b in books:
            pct = int(round(float((b.get("place") or {}).get("progress_pct") or 0)))
            extra = []
            if pct:
                extra.append(f"{pct}%")
            if b.get("mark_count"):
                extra.append(f"{b['mark_count']} marks")
            if b.get("spoken_count"):
                extra.append(f"{b['spoken_count']} spoken")
            meta = f" · {', '.join(extra)}" if extra else ""
            author = f" — {b['author']}" if b.get("author") else ""
            lines.append(f"- [{b['id']}] {b['title']}{author} ({b['format']}, {b['status']}{meta}) · note: {b['note_path']}")
        return "\n".join(lines)

    if name == "reading_search":
        got = _call("GET", "/api/search", query={
            "q": str(args.get("query") or ""),
            "text": "1" if args.get("search_text") else "",
            "limit": str(args.get("limit") or 20),
        })
        return json.dumps(got, indent=2, ensure_ascii=False)

    if name == "reading_book":
        ref = quote(str(args["book"]), safe="")
        got = _call("GET", f"/api/books/{ref}")
        b = got["book"]
        ch_lines = [f"  {c['index']}: {c['title']}" + (f" (p. {c['page']})" if c.get("page") else "") for c in got.get("chapters") or []]
        header = (
            f"{b['title']}" + (f" by {b['author']}" if b.get("author") else "")
            + f"\nID: {b['id']}\nFile: {b.get('file_path') or b['filename']} ({b['format']})"
            + f"\nStatus: {b['status']} · Marks: {b['mark_count']} · Spoken notes: {b['spoken_count']}"
            + f"\nNote: {b['note_path']} ({'exists' if b['note_exists'] else 'not created yet'})"
            + f"\nWords: {got.get('total_words', 0)} · Chapters: {len(ch_lines)}"
        )
        return header + ("\n\nChapters:\n" + "\n".join(ch_lines[:120]) if ch_lines else "")

    if name == "reading_read":
        ref = quote(str(args["book"]), safe="")
        q = {
            "chapter": str(args["chapter"]) if args.get("chapter") is not None else "",
            "para_id": str(args["para_id"]) if args.get("para_id") else "",
            "query": str(args["query"]) if args.get("query") else "",
            "offset": str(args.get("offset") or 0),
            "limit": str(args.get("limit") or 25),
        }
        got = _call("GET", f"/api/books/{ref}/read", query=q)
        paras = got.get("matches") if "matches" in got else got.get("paragraphs") or []
        if not paras:
            return "No matching paragraphs found."
        out = []
        if got.get("chapter"):
            out.append(f"Chapter {got['chapter']['index']}: {got['chapter']['title']}")
        for p in paras:
            pg = f" p.{p['page']}" if p.get("page") else ""
            out.append(f"\n[{p['id']}{pg} · {p['kind']}] {p['text']}")
            for s in p.get("sentences") or []:
                out.append(f"  ({s['id']}) {s['text']}")
        if got.get("next_offset") is not None:
            out.append(f"\n(More available — call again with offset={got['next_offset']})")
        return "\n".join(out)

    if name == "reading_read_note":
        ref = quote(str(args["book"]), safe="")
        got = _call("GET", f"/api/books/{ref}/note")
        return f"Note path: {got['note_path']} (on disk: {got['note_exists']})\n\n{got['markdown']}"

    if name == "reading_add_note":
        ref = quote(str(args["book"]), safe="")
        body = {"by": AGENT}
        for k in ("note", "sent_id", "para_id", "scope", "color"):
            if args.get(k) is not None:
                body[k] = args[k]
        got = _call("POST", f"/api/books/{ref}/note", body=body)
        return json.dumps(got, indent=2, ensure_ascii=False)

    if name == "reading_set_status":
        ref = quote(str(args["book"]), safe="")
        got = _call("PATCH", f"/api/books/{ref}", body={"status": args["status"]})
        b = got["book"]
        return f"Updated {b['title']} ({b['id']}) status to {b['status']}."

    if name == "reading_add_book":
        got = _call("POST", "/api/books/add-path", body={"path": args["path"], "source": AGENT})
        b = got["book"]
        dup = " (already in library)" if got.get("duplicate") else ""
        return f"Added {b['title']} [{b['id']}] as {b['status']} at {b.get('file_path') or b['filename']}{dup}."

    raise ToolError(f"Unknown tool: {name}")


def _send(msg: dict) -> None:
    line = json.dumps(msg, ensure_ascii=False) + "\n"
    with _OUT_LOCK:
        sys.stdout.write(line)
        sys.stdout.flush()


def _handle_call(req_id, name: str, args: dict) -> None:
    try:
        text = _run_tool(name, args or {})
        _send({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": text}]}})
    except ToolError as exc:
        _send({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True}})
    except Exception as exc:
        _send({"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": f"Unexpected error: {exc}"}], "isError": True}})


def main() -> int:
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        method = msg.get("method")
        req_id = msg.get("id")
        if method == "initialize":
            _send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": PROTOCOL,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "loam-reading", "version": "1.0.1"},
                },
            })
        elif method == "notifications/initialized":
            continue
        elif method == "ping":
            _send({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            params = msg.get("params") or {}
            t = threading.Thread(
                target=_handle_call,
                args=(req_id, params.get("name") or "", params.get("arguments") or {}),
                daemon=True,
            )
            t.start()
        elif req_id is not None:
            _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
