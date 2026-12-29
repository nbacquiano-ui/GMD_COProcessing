"""Shared Google Sheets ('Responses') uploader + persistent offline pending queue.

Starts with "_" so script_registry.py does not list it as a standalone menu tool.
Used by both _mbi_preview.py (when saving) and plugin.py (QGIS-wide background auto-retry
so pending uploads still go through even after the MBI Coverage Selector window is closed).
"""

import getpass
import hashlib
import json
import os
import threading
import urllib.request
from datetime import datetime

GSHEET_WEBAPP_URL = (
    "https://script.google.com/macros/s/"
    "AKfycbxm3DS4nklwYuSw0HFLFNMvs03iQt9QjiOn8QOyxSBtT0UQ1PE6-NY95Xlqpf5KqpwK/exec"
)
GSHEET_PENDING_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "_mbi_gsheet_pending.json"
)
GSHEET_SUBMITTED_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "_mbi_gsheet_submitted.json"
)
GSHEET_COLUMNS = (
    "fid",
    "case_uuid",
    "old_geocode",
    "region",
    "province",
    "city_mun",
    "barangay",
    "mbi_level",
    "involved_areas",
    "involved_brgys",
    "count_involved_areas",
    "num_bldg_pts",
    "est_hhcount",
    "geocode",
    "coverage_status",
    "remarks",
    "saved_at",
    "submitted_by",
    "source_file",
)
GSHEET_COL_ALIASES = {
    "case_uuid": ("case_uuid", "map_uuid", "uuid"),
    "involved_brgys": ("involved_brgys", "involved_bgys"),
    "count_involved_areas": ("count_involved_areas", "count_involved_area", "ount_involved_area"),
    "saved_at": ("saved_at", "date_time", "timestamp"),
}
_FINGERPRINT_IGNORE_COLS = frozenset({"saved_at", "submitted_by", "source_file"})

_QUEUE_LOCK = threading.Lock()
_SYNC_LOCK = threading.Lock()
_SYNCING = False


def json_val(val):
    if val is None:
        return ""
    if hasattr(val, "isNull") and val.isNull():
        return ""
    if isinstance(val, (int, float, bool)):
        return val
    s = str(val)
    return "" if s == "NULL" else s


def default_submitted_by():
    try:
        return getpass.getuser() or ""
    except Exception:
        return ""


def build_rows_from_layer(cuts_layer, submitted_by="", source_file=""):
    """Extract ONLY the 19 columns used by the 'Responses' Google Sheet."""
    fields = cuts_layer.fields()
    field_names_low = {fld.name().lower() for fld in fields}
    legacy_schema = (
        "assigned_ea" in field_names_low
        and "old_geocode" not in field_names_low
    )
    fallback_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    submitter = (submitted_by or "").strip() or default_submitted_by()
    src_file = (source_file or "").strip()
    rows = []
    for idx, feat in enumerate(cuts_layer.getFeatures(), start=1):
        raw = {"fid": idx}
        for fld in fields:
            key = fld.name().lower()
            val = json_val(feat[fld.name()])
            if key == "fid" and val != "":
                raw["fid"] = val
            else:
                raw[key] = val

        if legacy_schema:
            raw["old_geocode"] = raw.get("geocode", "")
            raw["geocode"] = raw.get("assigned_ea", "")

        row = {}
        for col in GSHEET_COLUMNS:
            candidates = GSHEET_COL_ALIASES.get(col, (col,))
            val = ""
            for cand in candidates:
                if cand in raw and raw[cand] != "":
                    val = raw[cand]
                    break
            row[col] = val
        # Keep singular alias for column K only in case sheet header is 'count_involved_area'
        row["count_involved_area"] = row.get("count_involved_areas", "")
        if not row.get("saved_at"):
            row["saved_at"] = fallback_ts
        if submitter:
            row["submitted_by"] = submitter
        if src_file:
            row["source_file"] = src_file
        rows.append(row)
    return rows


def post_rows(rows):
    """POST rows JSON to the Google Apps Script Web App. Returns (ok, appended, start_row, err)."""
    if not rows:
        return True, 0, None, ""
    body = json.dumps({"rows": rows}).encode("utf-8")
    req = urllib.request.Request(
        GSHEET_WEBAPP_URL,
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
        if data.get("ok"):
            return True, int(data.get("appended", len(rows))), data.get("startRow"), ""
        return False, 0, None, str(data.get("error") or raw[:200])
    except Exception as exc:
        return False, 0, None, str(exc)


def load_pending_queue():
    try:
        if os.path.isfile(GSHEET_PENDING_PATH):
            with open(GSHEET_PENDING_PATH, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, list):
                return data
    except Exception:
        pass
    return []


def _save_pending_queue_unlocked(queue):
    tmp = GSHEET_PENDING_PATH + ".tmp"
    if not queue:
        for p in (GSHEET_PENDING_PATH, tmp):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass
        return
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(queue, fh, ensure_ascii=False)
    os.replace(tmp, GSHEET_PENDING_PATH)


def pending_counts():
    """Return (batch_count, total_row_count) currently waiting in the offline queue."""
    with _QUEUE_LOCK:
        queue = load_pending_queue()
    return len(queue), sum(len(b.get("rows") or []) for b in queue)


def rows_fingerprint(rows):
    """Stable content hash of the rows being submitted (detects exact duplicates,
    ignoring metadata-only differences in saved_at, submitted_by, and source_file)."""
    stripped = [{k: v for k, v in r.items() if k not in _FINGERPRINT_IGNORE_COLS} for r in rows]
    canonical = json.dumps(stripped, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _load_submitted_history():
    try:
        if os.path.isfile(GSHEET_SUBMITTED_PATH):
            with open(GSHEET_SUBMITTED_PATH, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_submitted_history_unlocked(hist):
    tmp = GSHEET_SUBMITTED_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(hist, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, GSHEET_SUBMITTED_PATH)


def find_submitted(rows):
    """Return prior submission/pending info dict if these exact rows were already submitted or queued."""
    fp = rows_fingerprint(rows)
    with _QUEUE_LOCK:
        for b in load_pending_queue():
            if b.get("fingerprint") == fp:
                return {
                    "status": "pending",
                    "file_name": b.get("file_name", ""),
                    "submitted_at": b.get("queued_at", ""),
                    "row_count": len(b.get("rows") or []),
                }
        hist = _load_submitted_history()
        info = hist.get(fp)
        if info:
            return {
                "status": "submitted",
                "file_name": info.get("file_name", ""),
                "submitted_at": info.get("submitted_at", ""),
                "row_count": info.get("row_count", len(rows)),
            }
    return None


def record_submitted(file_name, rows):
    fp = rows_fingerprint(rows)
    with _QUEUE_LOCK:
        hist = _load_submitted_history()
        hist[fp] = {
            "file_name": file_name,
            "submitted_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "row_count": len(rows),
        }
        _save_submitted_history_unlocked(hist)


def enqueue_batch(file_name, rows):
    fp = rows_fingerprint(rows)
    with _QUEUE_LOCK:
        queue = load_pending_queue()
        queue.append({
            "id": f"{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}_{file_name}",
            "file_name": file_name,
            "queued_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "fingerprint": fp,
            "rows": rows,
        })
        _save_pending_queue_unlocked(queue)


def flush_pending_async(on_done=None):
    """Flush queued offline batches in a background daemon thread (safe from both plugin.py
    and _mbi_preview.py; overlapping calls are ignored cleanly).

    on_done(sent_batches: int, sent_rows: int, last_err: str) is called from the worker thread
    when finished (callers touching Qt widgets should marshal via a Qt signal).
    """
    global _SYNCING
    with _SYNC_LOCK:
        if _SYNCING:
            return False
        if not load_pending_queue():
            return False
        _SYNCING = True

    def _worker():
        global _SYNCING
        sent_batches = 0
        sent_rows = 0
        last_err = ""
        try:
            while True:
                with _QUEUE_LOCK:
                    queue = load_pending_queue()
                    if not queue:
                        break
                    batch = queue[0]
                ok, n_app, _start, err = post_rows(batch.get("rows") or [])
                if not ok:
                    last_err = err
                    break
                with _QUEUE_LOCK:
                    queue = load_pending_queue()
                    if queue and queue[0].get("id") == batch.get("id"):
                        queue.pop(0)
                        _save_pending_queue_unlocked(queue)
                record_submitted(batch.get("file_name", ""), batch.get("rows") or [])
                sent_batches += 1
                sent_rows += n_app
        finally:
            with _SYNC_LOCK:
                _SYNCING = False
            if on_done is not None:
                try:
                    on_done(sent_batches, sent_rows, last_err)
                except Exception:
                    pass

    threading.Thread(target=_worker, daemon=True).start()
    return True
