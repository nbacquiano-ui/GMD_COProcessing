"""Pure-Python data models, constants, edit history (Undo/Redo), draft save/resume,
and geocode QA validation helpers for the MBI–EA Preview tab (_mbi_preview.py).

Starts with "_" so script_registry.py does not list it as a standalone menu tool.
Kept free of QGIS/Qt imports so it can be unit-tested independently.
"""

import json
import os
import re
from datetime import datetime

DIALOG_NAME = "MBIEAPreviewPanel"
DIALOG_TITLE = "MBI–EA Preview"
DIALOG_SUBTITLE = (
    "See which barangays and EAs overlap your MBI layer, pick who covers each area, and save your results."
)

# Default candidate field names for auto-detecting columns on MBI and EA layers
BGY_COLUMN_CANDIDATES = [
    "barangay", "bgy_name", "brgy_name", "barangay_name", "bgy", "bgy_geocode", "geocode",
]
EA_COLUMN_CANDIDATES = [
    "ea_geocode", "ea_name", "ean", "ea", "name", "geocode",
]
EA_GEOCODE_CANDIDATES = ["ea_geocode", "geocode", "ea_geo"]
PROV_CODE_CANDIDATES = ["prov_code", "province_code", "provcode", "psgc_prov"]
REGION_COLUMN_CANDIDATES = ["region", "reg_name", "region_name", "reg", "reg_code"]
PROVINCE_COLUMN_CANDIDATES = ["province", "prov_name", "province_name", "prov", "prov_code"]
CITY_MUN_COLUMN_CANDIDATES = [
    "city_mun", "citymun", "mun_name", "city_mun_name", "municipality", "city", "mun", "mun_code",
]

ASSIGNED_BGY_FIELD = "assigned_bgy"
ASSIGNED_EA_FIELD = "assigned_ea"
CLIPPED_LAYER_NAME = "mbi_ea_preview_clipped"
WHOLE_EA_LAYER_NAME = "mbi_ea_whole_preview"
EA_STATUS_UNCUT_COV = "Uncut (Covered)"
EA_STATUS_CUT_COV = "Cut & Covered"
EA_STATUS_CUT_REL = "Cut (Released MBI)"
EA_STATUS_PENDING = "Uncut (Pending)"
STATUS_PENDING = "0_Pending"
COVERED_COLOR = "#43a047"     # green  — Covered
UNCOVERED_COLOR = "#e53935"   # red    — Not Covered
SELECTED_COLOR = "#fbc02d"    # yellow — Selected row on map
PENDING_COLOR = "#8e24aa"     # purple — MBI still has no EA selected yet
# Boundary-alignment slivers between barangay MBI polygons and EA layers (e.g. 0.15% along a
# shared edge) count as fully covered rather than leaving fake '<1% Available' rows.
PREVIEW_SLIVER_SHARE = 0.005   # 0.5% of MBI area

NO_DATA = (
    "Choose an MBI Layer, check at least one EA Layer, confirm the Barangay and EA columns, "
    "then click Load Preview."
)

REMARKS_PRESETS = (
    "Disputed — pending PSO/LGU coordination",
    "Uninhabited / water body / forest",
    "Sliver / boundary alignment artifact",
    "No building or household inside MBI",
    "Covered by adjacent province/region",
    "For field verification",
)

DRAFT_EXTENSION = ".mbi_draft.json"
DRAFT_SCHEMA_VERSION = 1
_GEOCODE_14_RE = re.compile(r"^\d{14}$")


class IntersectionHit:
    """One intersecting (MBI feature, EA feature) pair."""

    __slots__ = (
        "hit_id", "mbi_fid", "mbi_uuid", "mbi_type", "mbi_level", "mbi_area",
        "ea_uid", "ea_layer_id", "ea_layer_name", "ea_fid",
        "region_val", "province_val", "city_mun_val", "prov_code", "bgy_val", "ea_val", "ea_geocode",
        "inter_geom", "inter_area", "ea_geom",
        "covered", "kept_geom", "kept_area", "avail_geom", "avail_area",
        "cut_not_cov_geom", "cut_not_cov_area", "can_pick",
    )

    def __init__(self, hit_id, mbi_fid, mbi_uuid, mbi_type, mbi_level, mbi_area,
                 ea_uid, ea_layer_id, ea_layer_name, ea_fid,
                 bgy_val, ea_val, inter_geom, inter_area, ea_geom,
                 region_val="", province_val="", city_mun_val="", prov_code="", ea_geocode=""):
        self.hit_id = hit_id
        self.mbi_fid = mbi_fid
        self.mbi_uuid = mbi_uuid
        self.mbi_type = mbi_type
        self.mbi_level = mbi_level
        self.mbi_area = mbi_area
        self.ea_uid = ea_uid
        self.ea_layer_id = ea_layer_id
        self.ea_layer_name = ea_layer_name
        self.ea_fid = ea_fid
        self.region_val = region_val or "(No Region)"
        self.province_val = province_val or "(No Province)"
        self.city_mun_val = city_mun_val or "(No City/Mun)"
        self.prov_code = prov_code or ""
        self.bgy_val = bgy_val
        self.ea_val = ea_val
        self.ea_geocode = ea_geocode or ea_val
        self.inter_geom = inter_geom
        self.inter_area = inter_area
        self.ea_geom = ea_geom
        self.covered = False
        self.kept_geom = None
        self.kept_area = 0.0
        self.avail_geom = inter_geom
        self.avail_area = inter_area
        self.cut_not_cov_geom = None
        self.cut_not_cov_area = 0.0
        self.can_pick = True

    @property
    def mbi_key(self):
        return self.mbi_uuid.strip() if self.mbi_uuid and self.mbi_uuid.strip() else f"fid:{self.mbi_fid}"

    @property
    def share(self):
        return (self.inter_area / self.mbi_area) if self.mbi_area > 0 else 0.0

    @property
    def kept_share(self):
        return (self.kept_area / self.mbi_area) if self.mbi_area > 0 else 0.0

    @property
    def avail_share(self):
        return (self.avail_area / self.mbi_area) if self.mbi_area > 0 else 0.0

    @property
    def mbi_label(self):
        return self.mbi_uuid.strip() if self.mbi_uuid else f"{self.mbi_type or 'MBI'} #{self.mbi_fid}"


class MBIEntry:
    """One unique MBI (grouped by case_uuid when present; tracks all backing feature IDs)."""

    __slots__ = ("fid", "uuid", "mbi_type", "mbi_level", "side_name", "region", "province",
                 "city_mun", "prov_code", "geocode", "geom", "area", "hits", "all_fids", "fid_bgy", "fid_attrs")

    def __init__(self, fid, uuid, mbi_type, mbi_level, side_name, geom, area,
                 region="", province="", city_mun="", prov_code="", geocode=""):
        self.fid = fid
        self.uuid = uuid
        self.mbi_type = mbi_type
        self.mbi_level = mbi_level
        self.side_name = side_name
        self.region = region
        self.province = province
        self.city_mun = city_mun
        self.prov_code = prov_code
        self.geocode = geocode
        self.geom = geom
        self.area = area
        self.hits = []      # list[IntersectionHit]
        self.all_fids = [fid]
        self.fid_bgy = {}   # fid -> barangay name / geocode on that MBI row
        self.fid_attrs = {} # fid -> list of original attribute values from MBI layer

    @property
    def label(self):
        return self.uuid.strip() if self.uuid else f"{self.mbi_type or 'MBI'} #{self.fid}"


def _area_text(m2):
    if m2 <= 0:
        return "0 m²"
    return f"{m2 / 10000:,.2f} ha" if m2 >= 10000 else f"{m2:,.1f} m²"


# ──────────────── Undo / Redo history ────────────────
class EditHistory:
    """Bounded Undo/Redo stack storing (mbi_order, mbi_remarks) snapshots."""

    def __init__(self, max_steps=100):
        self.max_steps = max_steps
        self._undo = []
        self._redo = []

    @staticmethod
    def _clone(order, remarks):
        o = {k: list(v) for k, v in (order or {}).items() if v}
        r = {k: v.strip() for k, v in (remarks or {}).items() if v and v.strip()}
        return o, r

    def clear(self):
        self._undo.clear()
        self._redo.clear()

    def push(self, order, remarks):
        snap = self._clone(order, remarks)
        if self._undo and self._undo[-1] == snap:
            return
        self._undo.append(snap)
        if len(self._undo) > self.max_steps:
            self._undo.pop(0)
        self._redo.clear()

    @property
    def can_undo(self):
        return bool(self._undo)

    @property
    def can_redo(self):
        return bool(self._redo)

    def undo(self, current_order, current_remarks):
        if not self._undo:
            return None
        self._redo.append(self._clone(current_order, current_remarks))
        return self._undo.pop()

    def redo(self, current_order, current_remarks):
        if not self._redo:
            return None
        self._undo.append(self._clone(current_order, current_remarks))
        return self._redo.pop()


# ──────────────── Draft save / resume ────────────────
def serialize_draft(mbi_order, mbi_remarks, hits, mbi_layer_name="", filename="", folder=""):
    """Build a JSON-serializable draft dict using stable EA keys (ea_geocode, bgy_val, ea_val)
    so drafts can be resumed across QGIS restarts."""
    selections = {}
    for mkey, hids in (mbi_order or {}).items():
        picks = []
        for hid in hids:
            h = hits.get(hid)
            if h is None:
                continue
            picks.append({
                "ea_geocode": h.ea_geocode or "",
                "bgy_val": h.bgy_val or "",
                "ea_val": h.ea_val or "",
            })
        if picks:
            selections[mkey] = picks
    remarks = {k: v.strip() for k, v in (mbi_remarks or {}).items() if v and v.strip()}
    return {
        "schema_version": DRAFT_SCHEMA_VERSION,
        "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "mbi_layer_name": mbi_layer_name or "",
        "filename": filename or "",
        "folder": folder or "",
        "selections": selections,
        "remarks": remarks,
    }


def save_draft_file(path, draft_dict):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(draft_dict, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def load_draft_file(path):
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("Draft file is not a valid JSON object.")
    return data


def match_draft_to_hits(draft_dict, hits, valid_mbi_keys):
    """Map a loaded draft back to current (mbi_order, mbi_remarks).
    Returns (new_order, new_remarks, stats_dict)."""
    by_mkey = {}
    for h in hits.values():
        by_mkey.setdefault(h.mbi_key, []).append(h)

    new_order = {}
    matched_picks = 0
    missed_picks = 0
    for mkey, picks in (draft_dict.get("selections") or {}).items():
        cand = by_mkey.get(mkey)
        if not cand:
            missed_picks += len(picks or [])
            continue
        order = []
        for p in (picks or []):
            p_geo = (p.get("ea_geocode") or "").strip().lower()
            p_bgy = (p.get("bgy_val") or "").strip().lower()
            p_ea = (p.get("ea_val") or "").strip().lower()
            found = None
            if p_geo:
                for h in cand:
                    if (h.ea_geocode or "").strip().lower() == p_geo and h.hit_id not in order:
                        found = h
                        break
            if found is None:
                for h in cand:
                    if ((h.bgy_val or "").strip().lower() == p_bgy
                            and (h.ea_val or "").strip().lower() == p_ea
                            and h.hit_id not in order):
                        found = h
                        break
            if found is not None:
                order.append(found.hit_id)
                matched_picks += 1
            else:
                missed_picks += 1
        if order:
            new_order[mkey] = order

    new_remarks = {}
    matched_remarks = 0
    missed_remarks = 0
    for mkey, text in (draft_dict.get("remarks") or {}).items():
        cleaned = (text or "").strip()
        if not cleaned:
            continue
        if mkey in valid_mbi_keys:
            new_remarks[mkey] = cleaned
            matched_remarks += 1
        else:
            missed_remarks += 1

    return new_order, new_remarks, {
        "matched_picks": matched_picks,
        "missed_picks": missed_picks,
        "matched_remarks": matched_remarks,
        "missed_remarks": missed_remarks,
    }


# ──────────────── Geocode QA guardrail ────────────────
def is_valid_14digit_geocode(value):
    s = "" if value is None else str(value).strip()
    return bool(_GEOCODE_14_RE.match(s))


def validate_geocodes_in_rows(rows):
    """Check rows (dicts with 'old_geocode', 'geocode', 'coverage_status', 'case_uuid')
    for blank or non-14-digit geocodes. Returns a list of human-readable warning strings."""
    bad_old = []
    bad_new = []
    for idx, r in enumerate(rows or (), start=1):
        label = (r.get("case_uuid") or f"row #{idx}")
        old_g = "" if r.get("old_geocode") is None else str(r.get("old_geocode")).strip()
        new_g = "" if r.get("geocode") is None else str(r.get("geocode")).strip()
        status = (r.get("coverage_status") or "").strip().lower()
        if not is_valid_14digit_geocode(old_g):
            bad_old.append(f"{label} (old_geocode='{old_g or 'blank'}')")
        # Covered rows must have a valid 14-digit geocode; Not-Covered remainder rows may have
        # a blank geocode (when remarked with no EA), so only flag them if non-empty and invalid.
        is_covered_row = status in ("1_covered", "covered")
        if is_covered_row:
            if not is_valid_14digit_geocode(new_g):
                bad_new.append(f"{label} (geocode='{new_g or 'blank'}')")
        elif new_g and not is_valid_14digit_geocode(new_g):
            bad_new.append(f"{label} (geocode='{new_g}')")

    warnings = []
    if bad_old:
        sample = ", ".join(bad_old[:5])
        more = f" (+{len(bad_old) - 5} more)" if len(bad_old) > 5 else ""
        warnings.append(f"{len(bad_old):,} row(s) have missing or non-14-digit old_geocode: {sample}{more}")
    if bad_new:
        sample = ", ".join(bad_new[:5])
        more = f" (+{len(bad_new) - 5} more)" if len(bad_new) > 5 else ""
        warnings.append(f"{len(bad_new):,} row(s) have missing or non-14-digit geocode: {sample}{more}")
    return warnings
