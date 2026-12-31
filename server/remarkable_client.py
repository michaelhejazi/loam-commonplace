"""Optional loopback client for a peer `remarkable.sync` v2 plugin service.

Commonplace stays completely independent: when no `remarkable.sync` v2 service is
advertised by Loam's plugin gateway (or on an older Loam without
`LOAM_PLUGIN_SERVICES_URL`), `is_available()` returns False, no requests are sent,
and the UI hides all reMarkable controls. When `remarkable` IS installed and on,
Commonplace acts strictly as its client: sending book files with Commonplace's own
paragraph/sentence anchor maps, pushing phone reading place and Finished moves,
and pulling/merging tablet annotations into Commonplace's per-book notes.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import quote, urlencode

from store import _parse_iso_ts, is_ts_strictly_newer

CONSUMER_ID = "reading"
MIN_SERVICE_VERSION = 2
_WORD_RE = re.compile(r"[a-z0-9]+", re.IGNORECASE)
_STATUS_KEYS = (
    "paired",
    "paused_since",
    "paused_reason",
    "paused_detail",
    "last_sync_at",
    "fallback_place_mode",
    "device_model",
    "devices",
)
_BOOK_META_KEYS = (
    "on_remarkable",
    "remarkable_doc_id",
    "removed_from_remarkable",
    "fallback_page",
    "tablet_page",
    "last_synced_at",
    "device_model",
    "state",
    "in_finished",
    "state_updated_at",
    "error",
    "error_stage",
    "error_detail",
    "annotations_revision",
)


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _norm_words(text: str) -> list[str]:
    return _WORD_RE.findall((text or "").lower())


def _norm_compact(text: str) -> str:
    return " ".join(_norm_words(text))


def restore_quote(hl_text: str, source: str) -> str:
    """Recover a highlight's exact punctuation and spacing from the book's own prose."""
    if not hl_text or not source:
        return hl_text
    idx: list[int] = []
    comp: list[str] = []
    for i, ch in enumerate(source):
        if not ch.isspace():
            comp.append(ch.lower())
            idx.append(i)
    src_c = "".join(comp)
    hl_c = "".join(ch.lower() for ch in hl_text if not ch.isspace())
    if len(hl_c) < 8:
        return hl_text
    k = min(14, max(6, len(hl_c) // 4))
    start = src_c.find(hl_c[:k])
    if start < 0:
        return hl_text
    end_key = hl_c[-k:]
    end = src_c.find(end_key, start + max(0, len(hl_c) - k - 12))
    if end < 0:
        end = src_c.find(end_key, start)
    if end < 0:
        return hl_text
    end += k - 1
    span = end - start + 1
    if span < len(hl_c) * 0.8 or span > len(hl_c) * 1.25:
        return hl_text
    return " ".join(source[idx[start]: idx[end] + 1].split())


def slim_anchor_map(bmap: dict[str, Any]) -> dict[str, Any]:
    """Return a compact `{chapters, paragraphs}` anchor map for `remarkable.sync` v2."""
    chapters = [
        {
            "index": int(c.get("index") or 0),
            "title": str(c.get("title") or ""),
            "doc_path": str(c.get("doc_path") or ""),
        }
        for c in (bmap.get("chapters") or [])
        if isinstance(c, dict)
    ]
    paragraphs = []
    for p in bmap.get("paragraphs") or []:
        if not isinstance(p, dict) or not p.get("id"):
            continue
        item: dict[str, Any] = {
            "id": str(p["id"]),
            "index": int(p.get("index") or 0),
            "chapter_index": int(p.get("chapter_index") or 0),
            "kind": str(p.get("kind") or "paragraph"),
            "text": str(p.get("text") or ""),
            "sentences": [
                {"id": str(s["id"]), "text": str(s.get("text") or "")}
                for s in (p.get("sentences") or [])
                if isinstance(s, dict) and s.get("id")
            ],
        }
        if p.get("page") is not None:
            item["page"] = p["page"]
        if isinstance(p.get("figure"), dict):
            item["figure"] = {
                k: v for k, v in p["figure"].items() if k in ("caption", "alt", "label")
            }
        if isinstance(p.get("table"), dict):
            item["table"] = p["table"]
        paragraphs.append(item)
    return {"chapters": chapters, "paragraphs": paragraphs}


def _resolve_highlight_in_book_map(
    bmap: dict[str, Any],
    *,
    raw_text: str,
    para_id: str | None,
    sent_id: str | None,
    scope: int,
    candidate_para_ids: list[str],
) -> tuple[str | None, str | None, int, str]:
    """Refine `(para_id, sent_id, scope, quote)` against Commonplace's own `book_map`."""
    paras = bmap.get("paragraphs") or []
    para_by_id = {str(p["id"]): p for p in paras if isinstance(p, dict) and p.get("id")}
    para_order = [str(p["id"]) for p in paras if isinstance(p, dict) and p.get("id")]
    idx_by_id = {pid: i for i, pid in enumerate(para_order)}

    def _quote_for(pid: str | None, text: str) -> str:
        if not pid or pid not in idx_by_id:
            return text
        i = idx_by_id[pid]
        span = " ".join(
            str((para_by_id.get(cid) or {}).get("text") or "")
            for cid in para_order[max(0, i - 1): i + 3]
        )
        return restore_quote(text, span)

    if para_id and sent_id and para_id in para_by_id:
        p = para_by_id[para_id]
        if any(str(s.get("id")) == sent_id for s in (p.get("sentences") or [])):
            return para_id, sent_id, max(1, min(3, int(scope or 1))), _quote_for(para_id, raw_text)

    needle = _norm_compact(raw_text)
    needle_words = set(needle.split())

    def _score(p: dict[str, Any]) -> tuple[float, str | None, int]:
        if p.get("kind") in ("figure", "table"):
            return (0.0, None, 1)
        sents = p.get("sentences") or []
        if not sents:
            return (0.0, None, 1)
        for s in sents:
            if needle and needle in _norm_compact(s.get("text") or ""):
                return (1.0, str(s["id"]), 1)
        if needle and needle in _norm_compact(p.get("text") or ""):
            best_sid = str(sents[0]["id"])
            best_ov = -1
            for s in sents:
                ov = len(needle_words & set(_norm_words(s.get("text") or "")))
                if ov > best_ov:
                    best_ov = ov
                    best_sid = str(s["id"])
            hits = sum(1 for s in sents if len(needle_words & set(_norm_words(s.get("text") or ""))) >= 2)
            return (0.98, best_sid, 3 if hits >= 3 else (2 if hits == 2 else 1))
        if not needle_words:
            return (0.0, None, 1)
        p_words = set(_norm_words(p.get("text") or ""))
        recall = len(needle_words & p_words) / max(1, len(needle_words))
        if recall < 0.35:
            return (0.0, None, 1)
        best_sid = str(sents[0]["id"])
        best_sc = -1.0
        for s in sents:
            sw = set(_norm_words(s.get("text") or ""))
            if not sw:
                continue
            sc = len(needle_words & sw) / max(1, min(len(needle_words), len(sw)))
            if sc > best_sc:
                best_sc = sc
                best_sid = str(s["id"])
        return (round(0.85 * recall, 4), best_sid, 1)

    search_ids: list[str] = []
    for cid in ([para_id] if para_id else []) + list(candidate_para_ids or []):
        if cid and cid in para_by_id and cid not in search_ids:
            search_ids.append(cid)

    best_pid: str | None = None
    best_sid: str | None = None
    best_scope = 1
    best_score = 0.0
    for cid in search_ids:
        sc, sid, sp = _score(para_by_id[cid])
        if sc > best_score and sid:
            best_score, best_pid, best_sid, best_scope = sc, cid, sid, sp

    if best_pid and best_score >= 0.45:
        return best_pid, best_sid, best_scope, _quote_for(best_pid, raw_text)

    if para_id and para_id in para_by_id:
        p = para_by_id[para_id]
        sents = p.get("sentences") or []
        if p.get("kind") not in ("figure", "table") and sents:
            return para_id, str(sents[0]["id"]), 1, _quote_for(para_id, raw_text)

    for cid in search_ids:
        p = para_by_id[cid]
        sents = p.get("sentences") or []
        if p.get("kind") not in ("figure", "table") and sents:
            return cid, str(sents[0]["id"]), 1, _quote_for(cid, raw_text)

    return None, None, 1, raw_text


class RemarkableClient:
    """Thread-safe loopback client connecting Commonplace to an optional `remarkable.sync` v2 service."""

    def __init__(self, store: Any) -> None:
        self.store = store
        self._cache_lock = threading.Lock()
        self._cache: dict[str, Any] = {"source": "", "url": None, "ts": 0.0, "known": False}
        self._pull_lock = threading.Lock()
        self._reg_lock = threading.Lock()
        self._callback_url: str | None = None
        self._registered_key: tuple[str, str | None] | None = None
        self._last_rev: int = 0
        self._last_pull_mono: float = 0.0
        self._pull_scheduled = False

    def set_callback_port(self, port: int) -> None:
        if port and port > 0:
            self._callback_url = f"http://127.0.0.1:{int(port)}/service/events"

    # -------- Discovery (token-free loopback plugin gateway; never guesses ports) --------

    def _query_services(self, services_url: str, *, timeout: float = 2.5) -> tuple[bool, str | None]:
        sep = "&" if "?" in services_url else "?"
        try:
            req = urllib.request.Request(
                f"{services_url}{sep}interface=remarkable.sync",
                headers={"Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as res:
                body = json.loads(res.read().decode("utf-8"))
            if isinstance(body, dict) and isinstance(body.get("services"), list):
                for svc in body["services"]:
                    if not isinstance(svc, dict):
                        continue
                    if svc.get("interface") == "remarkable.sync" and svc.get("url"):
                        try:
                            ver = int(svc.get("version") or 1)
                        except (TypeError, ValueError):
                            ver = 1
                        if ver >= MIN_SERVICE_VERSION:
                            return True, str(svc["url"]).rstrip("/")
                return True, None
        except Exception:
            pass
        return False, None

    def discover(self, *, use_cache: bool = False, timeout: float = 2.5) -> str | None:
        override = (os.environ.get("REMARKABLE_SERVICE_URL") or "").strip().rstrip("/")
        if override:
            return override
        services_url = (os.environ.get("LOAM_PLUGIN_SERVICES_URL") or "").strip().rstrip("/")
        if not services_url:
            return None
        now = time.monotonic()
        if use_cache:
            with self._cache_lock:
                if self._cache["known"] and self._cache["source"] == services_url and (now - self._cache["ts"]) < 15.0:
                    return self._cache["url"]
        ok, url = self._query_services(services_url, timeout=timeout)
        with self._cache_lock:
            if ok:
                prev_url = self._cache.get("url")
                self._cache.update({"source": services_url, "url": url, "ts": now, "known": True})
                if url != prev_url:
                    self._registered_key = None
                    self._last_rev = 0
                return url
            if self._cache["known"] and self._cache["source"] == services_url and (now - self._cache["ts"]) < 60.0:
                return self._cache["url"]
            return None

    def is_available(self) -> bool:
        return self.discover(use_cache=True, timeout=1.2) is not None

    def call(
        self,
        method: str,
        rest: str,
        body: dict[str, Any] | None = None,
        *,
        timeout: int = 30,
        base_override: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        base = base_override or self.discover()
        if not base:
            return 503, {"ok": False, "error": "reMarkable plugin isn't running."}
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{base}{rest}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as res:
                raw = res.read().decode("utf-8")
                parsed = json.loads(raw) if raw else {}
                return int(res.status), parsed if isinstance(parsed, dict) else {"ok": True}
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read().decode("utf-8")
                parsed = json.loads(raw) if raw else {}
            except Exception:
                parsed = {"ok": False, "error": f"reMarkable answered HTTP {exc.code}."}
            return int(exc.code), parsed if isinstance(parsed, dict) else {"ok": False, "error": f"HTTP {exc.code}"}
        except Exception:
            return 503, {"ok": False, "error": "Couldn't reach the reMarkable plugin right now."}

    # -------- Consumer registration & legacy mapping claim --------

    def _known_book_ids(self) -> list[str]:
        ids: list[str] = []
        for b in self.store.list_books(include_missing=True):
            rm = b.get("remarkable") or {}
            if rm.get("on_remarkable") or rm.get("remarkable_doc_id"):
                ids.append(str(b["id"]))
        return ids

    def ensure_registered(self, *, base: str | None = None, force: bool = False) -> bool:
        url = base or self.discover(use_cache=True, timeout=1.5)
        if not url:
            return False
        key = (url, self._callback_url)
        with self._reg_lock:
            if not force and self._registered_key == key:
                return True
            payload: dict[str, Any] = {
                "consumer": CONSUMER_ID,
                "claim_external_ids": self._known_book_ids(),
            }
            if self._callback_url:
                payload["callback_url"] = self._callback_url
            code, out = self.call("POST", "/consumers/register", payload, timeout=8, base_override=url)
            if code < 400 and out.get("ok"):
                self._registered_key = key
                return True
            return False

    # -------- Pull status, places, finished state, and annotations from reMarkable --------

    def _has_active_local_ops(self) -> bool:
        for b in self.store.list_books():
            st = (b.get("remarkable") or {}).get("state")
            if st in ("preparing", "sending", "removing"):
                return True
        return False

    def maybe_schedule_pull(self, *, force: bool = False) -> None:
        """Non-blocking throttled pull used from browser reads and webhook notifications."""
        if not self.is_available():
            return
        now = time.monotonic()
        min_gap = 1.5 if (force or self._has_active_local_ops()) else 20.0
        if not force and (now - self._last_pull_mono) < min_gap:
            return
        if self._pull_scheduled:
            return
        self._pull_scheduled = True

        def _go() -> None:
            try:
                self.pull_updates(force_full=force)
            except Exception:
                pass
            finally:
                self._pull_scheduled = False

        threading.Thread(target=_go, daemon=True).start()

    def pull_updates(self, *, force_full: bool = False) -> dict[str, Any]:
        """Pull changed status & tracked documents from `remarkable.sync` v2 and merge locally."""
        if not self._pull_lock.acquire(blocking=force_full):
            return {"ok": True, "skipped": True}
        try:
            base = self.discover(use_cache=not force_full, timeout=2.0)
            if not base:
                return {"ok": False, "skipped": True, "reason": "unavailable"}
            self.ensure_registered(base=base, force=force_full)

            since = 0 if force_full else self._last_rev
            qs = urlencode({
                "consumer": CONSUMER_ID,
                "since_rev": str(since),
                "include_annotations": "1",
            })
            code, data = self.call("GET", f"/documents?{qs}", timeout=20, base_override=base)
            if code >= 400:
                return {"ok": False, "status": code, "error": data.get("error")}

            self._last_pull_mono = time.monotonic()
            remote_rev = int(data.get("revision") or 0)
            # If reMarkable restarted and revision reset below our cursor, do a full pull once
            if since > 0 and remote_rev < since:
                self._registered_key = None
                self.ensure_registered(base=base, force=True)
                qs_full = urlencode({"consumer": CONSUMER_ID, "since_rev": "0", "include_annotations": "1"})
                code, data = self.call("GET", f"/documents?{qs_full}", timeout=20, base_override=base)
                if code >= 400:
                    return {"ok": False, "status": code, "error": data.get("error")}
                remote_rev = int(data.get("revision") or 0)

            # 1. Sync engine status (write only if a field actually changed)
            rm_status = data.get("status")
            if isinstance(rm_status, dict):
                cur_st = self.store.get_remarkable_status()
                diff = {
                    k: rm_status.get(k)
                    for k in _STATUS_KEYS
                    if k in rm_status and cur_st.get(k) != rm_status.get(k)
                }
                if diff:
                    self.store.set_remarkable_status({k: rm_status.get(k) for k in _STATUS_KEYS if k in rm_status})

            # 2. Merge each updated document into Commonplace's library & book note
            updated_books = 0
            new_marks_total = 0
            for doc in data.get("documents") or []:
                if not isinstance(doc, dict):
                    continue
                bid = str(doc.get("external_id") or "").strip()
                if not bid:
                    continue
                rec = self.store.get_book_record(bid)
                if not rec:
                    continue
                changed, added = self._merge_doc(bid, rec, doc)
                if changed:
                    updated_books += 1
                new_marks_total += added

            if remote_rev > 0:
                self._last_rev = remote_rev
            self.store.reconcile_remarkable_places()
            return {"ok": True, "revision": remote_rev, "updated_books": updated_books, "new_marks": new_marks_total}
        finally:
            self._pull_lock.release()

    @staticmethod
    def _should_accept_remote_place(book_rec: dict[str, Any], remote_place: dict[str, Any]) -> bool:
        """Return True only when `remote_place` is genuinely newer, non-matching, and not dismissed."""
        if not isinstance(remote_place, dict):
            return False
        if not remote_place.get("para_id") or remote_place.get("page") is None:
            return False

        dismissed = book_rec.get("remarkable_place_dismissed")
        if isinstance(dismissed, dict):
            if (
                dismissed.get("page") == remote_place.get("page")
                and str(dismissed.get("at") or "") == str(remote_place.get("at") or "")
            ):
                return False
            d_dt = _parse_iso_ts(dismissed.get("at"))
            r_dt = _parse_iso_ts(remote_place.get("at"))
            if d_dt is not None and r_dt is not None and r_dt < d_dt:
                return False

        local_place = book_rec.get("place")
        if isinstance(local_place, dict):
            if local_place.get("para_id") and local_place.get("para_id") == remote_place.get("para_id"):
                return False
            if local_place.get("updated_at"):
                if not is_ts_strictly_newer(remote_place.get("at"), local_place.get("updated_at")):
                    return False

        return True

    def _merge_doc(self, book_id: str, book_rec: dict[str, Any], doc: dict[str, Any]) -> tuple[bool, int]:
        changed = False
        new_marks = 0
        device = str(doc.get("device_model") or "") or self.store.default_remarkable_device()
        copies = self.store.remarkable_copies(book_id)
        cur_rm = dict(copies.get(device) or {})
        on_dev = bool(doc.get("on_device")) and not bool(doc.get("removed_on_device"))

        # Finished state pushed from tablet (tag `finished` or moved into `Loam/Finished`)
        if doc.get("marked_finished") and book_rec.get("status") != "finished":
            self.store.set_status(book_id, "finished")
            changed = True
            others = [d for d, c in copies.items() if d != device and c.get("on_remarkable") and not c.get("in_finished")]
            if others:
                self.move_finished_async(book_id, devices=others)

        book_rec = self.store.get_book_record(book_id) or book_rec
        # Another tablet's page is not this copy's to clear, and an older one never replaces it
        held = book_rec.get("remarkable_place")
        held_device = str((held or {}).get("device") or device)

        # Tablet reading place: validate freshness, on-device state, and dismissal
        remote_place = doc.get("place")
        if isinstance(remote_place, dict) and remote_place.get("para_id") and remote_place.get("page") is not None:
            older = bool(
                held and held_device != device
                and not is_ts_strictly_newer(remote_place.get("at"), held.get("at"))
            )
            if older:
                pass
            elif on_dev and self._should_accept_remote_place(book_rec, remote_place):
                cur_place = book_rec.get("remarkable_place") or {}
                if (
                    cur_place.get("page") != remote_place.get("page")
                    or cur_place.get("para_id") != remote_place.get("para_id")
                    or cur_place.get("at") != remote_place.get("at")
                ):
                    self.store.update_remarkable_place(book_id, {**remote_place, "device": device})
                    changed = True
            elif held is not None and held_device == device:
                self.store.update_remarkable_place(book_id, None)
                changed = True
        elif held_device == device:
            cur_place = book_rec.get("remarkable_place")
            if cur_place is not None:
                # Preserve valid pre-v2 migrated tablet places only when the book is still
                # on-device at that same `last_rm_page`, never pushed from Commonplace,
                # and still passes freshness/dismissal checks.
                last_pushed_at = str(doc.get("last_pushed_at") or "")
                rm_page = doc.get("last_rm_page")
                keep_legacy = (
                    on_dev
                    and not last_pushed_at
                    and rm_page is not None
                    and cur_place.get("page") == rm_page
                    and self._should_accept_remote_place(book_rec, cur_place)
                )
                if not keep_legacy:
                    self.store.update_remarkable_place(book_id, None)
                    changed = True

        # Annotations (highlights, margin handwriting, inserted pages, page tags)
        remote_ann_rev = int(doc.get("annotations_revision") or 0)
        # A fresh copy counts its marks from the start again
        same_doc = cur_rm.get("remarkable_doc_id") in (None, doc.get("doc_id"))
        local_ann_rev = int(cur_rm.get("annotations_revision") or 0) if same_doc else 0
        anns = doc.get("annotations")
        if isinstance(anns, list) and remote_ann_rev > local_ann_rev and anns:
            bmap = self.store.get_book_map(book_id)
            para_by_id = {str(p["id"]): p for p in (bmap.get("paragraphs") or []) if p.get("id")}
            for ann in anns:
                if not isinstance(ann, dict):
                    continue
                ext_id = str(ann.get("external_id") or "").strip() or None
                raw_kind = str(ann.get("kind") or "highlight")
                kind = {
                    "highlight": "mark",
                    "page_tag": "mark",
                    "mark": "mark",
                    "margin_note": "margin_note",
                    "inserted_page": "inserted_page",
                }.get(raw_kind, "mark")
                para_id = ann.get("para_id")
                sent_id = ann.get("sent_id")
                scope = int(ann.get("scope") or 1)
                cands = list(ann.get("candidate_para_ids") or [])
                text = str(ann.get("text") or "")

                if raw_kind == "highlight":
                    raw_hl = str(ann.get("raw_text") or text)
                    para_id, sent_id, scope, text = _resolve_highlight_in_book_map(
                        bmap,
                        raw_text=raw_hl,
                        para_id=para_id,
                        sent_id=sent_id,
                        scope=scope,
                        candidate_para_ids=cands,
                    )
                else:
                    if not para_id or para_id not in para_by_id:
                        para_id = next((cid for cid in cands if cid in para_by_id), None)
                    if para_id and para_by_id[para_id].get("kind") in ("figure", "table"):
                        para_id = next(
                            (cid for cid in cands if cid in para_by_id and para_by_id[cid].get("kind") not in ("figure", "table")),
                            None,
                        )
                    if raw_kind == "margin_note" and para_id and para_id in para_by_id and not text:
                        text = str(para_by_id[para_id].get("text") or "")[:220]

                if not para_id and not sent_id:
                    continue
                try:
                    res = self.store.add_mark(
                        book_id,
                        sent_id=sent_id,
                        para_id=para_id,
                        scope=scope,
                        kind=kind,
                        source="remarkable",
                        color="green",
                        spoken_text=ann.get("transcription"),
                        custom_text=text,
                        page=ann.get("page"),
                        ink_image=ann.get("ink_image"),
                        needs_review=bool(ann.get("needs_review")),
                        page_tags=ann.get("page_tags"),
                        external_id=ext_id,
                        highlight_color=ann.get("highlight_color"),
                        device=device,
                        joined_ids=[str(i) for i in (ann.get("joined_ids") or []) if i],
                    )
                    if res.get("created"):
                        new_marks += 1
                    changed = True
                except (KeyError, ValueError):
                    continue

        # Book-level remarkable metadata patch (write only when changed)
        err_text = doc.get("error")
        if doc.get("error_code") == "too_large":
            err_text = "Too large to typeset on this server."
        elif doc.get("error_code") == "typst_missing":
            err_text = "Typst isn't available on this server."

        on_dev_raw = bool(doc.get("on_device"))
        on_dev_active = on_dev_raw and not bool(doc.get("removed_on_device"))
        in_fin = bool(doc.get("in_finished"))
        state = doc.get("state") or ("in_finished" if in_fin else ("synced" if on_dev_raw else "none"))
        if not on_dev_active:
            tablet_page = None
        elif "tablet_page" in doc:
            tablet_page = doc.get("tablet_page")
        elif not doc.get("fallback_page") and doc.get("last_rm_page") is not None:
            tablet_page = doc.get("last_rm_page")
        else:
            tablet_page = cur_rm.get("tablet_page")
        desired: dict[str, Any] = {
            "on_remarkable": on_dev_raw,
            "remarkable_doc_id": doc.get("doc_id"),
            "removed_from_remarkable": bool(doc.get("removed_on_device")),
            "fallback_page": doc.get("fallback_page"),
            "tablet_page": tablet_page,
            "last_synced_at": doc.get("last_synced_at") or cur_rm.get("last_synced_at"),
            "device_model": doc.get("device_model") or cur_rm.get("device_model"),
            "state": state,
            "in_finished": in_fin,
            "state_updated_at": doc.get("state_updated_at") or cur_rm.get("state_updated_at"),
            "error": err_text,
            "error_stage": doc.get("error_stage"),
            "error_detail": doc.get("error_detail"),
        }
        if remote_ann_rev > local_ann_rev or not same_doc:
            desired["annotations_revision"] = remote_ann_rev

        # Avoid churn on state_updated_at / last_synced_at alone for already-synced unchanged books
        meaningful_keys = (
            "on_remarkable",
            "remarkable_doc_id",
            "removed_from_remarkable",
            "fallback_page",
            "tablet_page",
            "device_model",
            "state",
            "in_finished",
            "error",
            "error_stage",
            "error_detail",
            "annotations_revision",
        )
        has_meta_diff = any(k in desired and cur_rm.get(k) != desired[k] for k in meaningful_keys)
        if has_meta_diff or new_marks > 0:
            if new_marks > 0:
                desired["new_from_remarkable_delta"] = new_marks
            self.store.update_book_remarkable_meta(book_id, desired, device=device)
            changed = True

        return changed, new_marks

    # -------- Outgoing actions: Send, Remove, Place, Finished move --------

    def start_send_book(self, book_id: str, *, wait: bool = False, device: str | None = None) -> tuple[int, dict[str, Any]]:
        base = self.discover()
        if not base:
            return 503, {"ok": False, "error": "reMarkable plugin isn't running."}

        st_code, st_body = self.call("GET", "/status", timeout=8, base_override=base)
        if st_code >= 400:
            return st_code, {"ok": False, "error": st_body.get("error") or "Couldn't reach the reMarkable plugin."}
        if not st_body.get("paired"):
            return 401, {
                "ok": False,
                "error": "reMarkable is not paired yet. Pair it in Settings › Plugins › reMarkable.",
                "kind": "not_paired",
            }

        offered = [str(d.get("id")) for d in (st_body.get("devices") or []) if isinstance(d, dict) and d.get("id")]
        if device and offered and device not in offered:
            return 400, {"ok": False, "error": "That tablet isn't one of yours. Choose your tablets in Settings › Plugins › reMarkable."}
        dev = device or (offered[0] if offered else str(st_body.get("device_model") or "")) or self.store.default_remarkable_device()

        summary = self.store.get_book_summary(book_id)
        if not summary:
            return 404, {"ok": False, "error": "Book not found."}
        book_rec = self.store.get_book_record(book_id) or {}
        src_path = self.store.book_file_path(book_rec)
        if not src_path.is_file():
            return 404, {"ok": False, "error": f"Book file not found: {summary.get('file_path') or src_path.name}"}

        now = _utc_now()
        self.store.update_book_remarkable_meta(book_id, {
            "state": "preparing",
            "state_updated_at": now,
            "error": None,
            "error_stage": None,
            "error_detail": None,
        }, device=dev)

        def _dispatch() -> tuple[int, dict[str, Any]]:
            try:
                self.ensure_registered(base=base)
                bmap = self.store.get_book_map(book_id)
                fmt = str(summary.get("format") or "epub").lower()
                payload: dict[str, Any] = {
                    "consumer": CONSUMER_ID,
                    "external_id": book_id,
                    "file_path": str(src_path),
                    "title": summary.get("clean_title") or summary.get("display_title") or summary.get("title") or book_id,
                    "author": summary.get("display_author") or summary.get("author") or "",
                    "subtitle": summary.get("subtitle") or "",
                    "format": fmt,
                    "folder": "Loam",
                    "finished_folder": "Loam/Finished",
                    "typeset": fmt == "epub",
                    "anchor_map": slim_anchor_map(bmap),
                    "sync": bool(wait),
                }
                if offered:
                    payload["device"] = dev
                place = book_rec.get("place")
                if summary.get("status") == "reading" and isinstance(place, dict) and place.get("para_id"):
                    payload["place"] = {"para_id": place["para_id"], "updated_at": place.get("updated_at")}
                if self._callback_url:
                    payload["callback_url"] = self._callback_url
                code, out = self.call("POST", "/documents/send", payload, timeout=300 if wait else 45, base_override=base)
                if code >= 400:
                    err_msg = out.get("error") or "Couldn't send this book to reMarkable."
                    if out.get("kind") == "too_large":
                        err_msg = "Too large to typeset on this server."
                    self.store.update_book_remarkable_meta(book_id, {
                        "state": "failed",
                        "error_stage": "prepare" if code in (413, 503) else "send",
                        "error": err_msg,
                        "error_detail": str(out.get("error") or err_msg)[:1200],
                        "state_updated_at": _utc_now(),
                    }, device=dev)
                    return code, out
                if wait and isinstance(out.get("document"), dict):
                    rec_now = self.store.get_book_record(book_id)
                    if rec_now:
                        self._merge_doc(book_id, rec_now, out["document"])
                return code, out
            except Exception as exc:
                self.store.update_book_remarkable_meta(book_id, {
                    "state": "failed",
                    "error_stage": "prepare",
                    "error": "Couldn't prepare this book.",
                    "error_detail": str(exc)[:1200],
                    "state_updated_at": _utc_now(),
                }, device=dev)
                return 500, {"ok": False, "error": str(exc)}

        if wait:
            return _dispatch()

        threading.Thread(target=_dispatch, daemon=True).start()
        return 200, {"ok": True, "state": "preparing"}

    def remove_book(self, book_id: str, *, device: str | None = None) -> tuple[int, dict[str, Any]]:
        """Take the book off one tablet, or off all of them without `device`."""
        copies = self.store.remarkable_copies(book_id)
        body: dict[str, Any] = {"consumer": CONSUMER_ID}
        if device:
            body["device"] = device
        code, out = self.call(
            "POST",
            f"/documents/{quote(book_id, safe='')}/remove",
            body,
            timeout=35,
        )
        if code >= 400:
            return code, out
        for dev in ([device] if device else list(copies) or [self.store.default_remarkable_device()]):
            self.store.drop_remarkable_copy(book_id, dev)
        held = (self.store.get_book_record(book_id) or {}).get("remarkable_place") or {}
        if not device or not held.get("device") or held.get("device") == device:
            self.store.update_remarkable_place(book_id, None, clear_dismiss=True)
        return 200, out

    def push_place_async(self, book_id: str, place: dict[str, Any] | None) -> None:
        if not isinstance(place, dict) or not place.get("para_id"):
            return

        def _go() -> None:
            try:
                base = self.discover(use_cache=True, timeout=1.5)
                if not base:
                    return
                code, out = self.call(
                    "POST",
                    f"/documents/{quote(book_id, safe='')}/place",
                    {
                        "consumer": CONSUMER_ID,
                        "para_id": place.get("para_id"),
                        "updated_at": place.get("updated_at") or _utc_now(),
                    },
                    timeout=15,
                    base_override=base,
                )
                if code < 400 and out.get("ok"):
                    copies = self.store.remarkable_copies(book_id)
                    for res in out.get("copies") or [out]:
                        dev = str(res.get("device") or "") or self.store.default_remarkable_device()
                        if dev not in copies or res.get("ok") is False:
                            continue
                        cur_rm = copies[dev]
                        patch: dict[str, Any] = {}
                        if not res.get("skipped"):
                            fb = res.get("fallback_page")
                            if cur_rm.get("fallback_page") != fb:
                                patch["fallback_page"] = fb
                            if res.get("mode") == "write":
                                tp = res.get("tablet_page") if res.get("tablet_page") is not None else res.get("page")
                                if tp is not None and cur_rm.get("tablet_page") != tp:
                                    patch["tablet_page"] = tp
                        elif res.get("reason") == "same_page" and res.get("page") is not None:
                            if not cur_rm.get("fallback_page") and cur_rm.get("tablet_page") != res.get("page"):
                                patch["tablet_page"] = res.get("page")
                        if patch:
                            self.store.update_book_remarkable_meta(book_id, patch, device=dev)
            except Exception:
                pass

        threading.Thread(target=_go, daemon=True).start()

    def move_finished_async(self, book_id: str, *, devices: list[str] | None = None) -> None:
        def _go(only: str | None = None) -> None:
            try:
                base = self.discover(use_cache=True, timeout=1.5)
                if not base:
                    return
                code, out = self.call(
                    "POST",
                    f"/documents/{quote(book_id, safe='')}/move",
                    {
                        "consumer": CONSUMER_ID,
                        "folder": "Loam/Finished",
                        "mark_finished": True,
                        "only_if_auto_move_finished": True,
                        **({"device": only} if only else {}),
                    },
                    timeout=20,
                    base_override=base,
                )
                for res in (out.get("copies") or [out]) if code < 400 and out.get("ok") else []:
                    if not res.get("moved"):
                        continue
                    now = _utc_now()
                    self.store.update_book_remarkable_meta(book_id, {
                        "on_remarkable": True,
                        "in_finished": True,
                        "state": "in_finished",
                        "last_synced_at": now,
                        "state_updated_at": now,
                        "error": None,
                        "error_stage": None,
                        "error_detail": None,
                    }, device=str(res.get("device") or "") or self.store.default_remarkable_device())
            except Exception:
                pass

        def _run() -> None:
            for only in devices or [None]:
                _go(only)

        threading.Thread(target=_run, daemon=True).start()
