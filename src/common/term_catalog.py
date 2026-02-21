from __future__ import annotations

import os
import re
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

import yaml

from src.common.config import env


# Normalize to improve matching across spacing/case/punctuation variants.
_NORM_RE = re.compile(r"[\s\-_/\\()\[\]{}<>.,:;|]+")


def _norm(s: str) -> str:
    s = str(s or "").strip().lower()
    if not s:
        return ""
    s = _NORM_RE.sub("", s)
    return s


@lru_cache(maxsize=1)
def _load_catalog() -> Dict[str, Any]:
    path = env("TERM_CATALOG_PATH", "config/term_catalog.yaml")
    if not path:
        return {}
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
                if isinstance(data, dict):
                    return data
    except Exception:
        return {}
    return {}


@lru_cache(maxsize=1)
def _index() -> Dict[str, Any]:
    """Build fast lookup indices.

    Returns:
      {
        "dims": {dim: {canonical: {"label":..., "synonyms": [...]} }},
        "syn2canon": {dim: {norm_syn: canonical}},
        "canon_set": {dim: set(canonical_ids)}
      }
    """
    data = _load_catalog() or {}

    dims: Dict[str, Dict[str, Dict[str, Any]]] = {}
    syn2canon: Dict[str, Dict[str, str]] = {}
    canon_set: Dict[str, set] = {}

    for dim in ["departments", "sites", "trades", "vendors", "contracts"]:
        raw = data.get(dim) or {}
        if not isinstance(raw, dict):
            continue
        dims[dim] = {}
        syn2canon[dim] = {}
        canon_set[dim] = set()

        for canon, meta in raw.items():
            c = str(canon or "").strip()
            if not c:
                continue
            canon_set[dim].add(c)
            m = meta if isinstance(meta, dict) else {}
            label = str(m.get("label") or "").strip()
            syns = m.get("synonyms") or []
            if isinstance(syns, str):
                syns = [syns]
            if not isinstance(syns, list):
                syns = []
            syn_list = []
            for s in syns:
                ss = str(s or "").strip()
                if ss:
                    syn_list.append(ss)
            # Always include canonical itself as a synonym.
            if c not in syn_list:
                syn_list.insert(0, c)
            # Prefer label in front for query expansion use.
            if label and label not in syn_list:
                syn_list.insert(0, label)

            dims[dim][c] = {"label": label, "synonyms": syn_list}

            for s in syn_list:
                k = _norm(s)
                if not k:
                    continue
                # First wins (prefer earlier entries)
                if k not in syn2canon[dim]:
                    syn2canon[dim][k] = c

    return {"dims": dims, "syn2canon": syn2canon, "canon_set": canon_set}


def canonicalize(dim: str, value: str) -> Optional[str]:
    """Return canonical ID if value matches catalog (canonical or synonym)."""
    dim = str(dim or "").strip()
    if not dim:
        return None
    val = str(value or "").strip()
    if not val:
        return None

    idx = _index()
    syn_map = (idx.get("syn2canon") or {}).get(dim) or {}
    canon_ids = (idx.get("canon_set") or {}).get(dim) or set()

    # Exact canonical
    if val in canon_ids:
        return val

    k = _norm(val)
    if not k:
        return None
    if k in syn_map:
        return syn_map[k]

    # Heuristic: if looks like an ID already, accept it.
    # (avoid breaking deployments where claims already use canonical IDs not listed yet)
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_\-]{0,63}", val):
        return val

    return None


def canonicalize_list(dim: str, values: List[str] | None) -> List[str]:
    out: List[str] = []
    seen = set()
    for v in values or []:
        vv = str(v or "").strip()
        if not vv:
            continue
        c = canonicalize(dim, vv) or vv
        if c in seen:
            continue
        seen.add(c)
        out.append(c)
    return out


def primary_label(dim: str, canonical: str) -> str:
    idx = _index()
    dims = (idx.get("dims") or {}).get(dim) or {}
    meta = dims.get(str(canonical or "").strip()) or {}
    lab = str(meta.get("label") or "").strip()
    if lab:
        return lab
    # fallback: first synonym if exists
    syns = meta.get("synonyms") or []
    if isinstance(syns, list) and syns:
        return str(syns[0] or "").strip()
    return str(canonical or "").strip()


def detect_hints(text: str) -> Dict[str, List[str]]:
    """Detect canonical terms present in text via synonym matching.

    Returns {"departments": [...], "sites": [...], "trades": [...]} with canonical IDs.
    """
    q = str(text or "")
    if not q.strip():
        return {"departments": [], "sites": [], "trades": []}

    norm_q = _norm(q)
    idx = _index()
    syn2canon = idx.get("syn2canon") or {}

    out: Dict[str, List[str]] = {"departments": [], "sites": [], "trades": []}

    for dim in ["departments", "sites", "trades"]:
        syn_map = syn2canon.get(dim) or {}
        found: List[str] = []
        seen = set()
        # Simple scan: if normalized synonym is a substring of normalized query
        for syn_norm, canon in syn_map.items():
            if not syn_norm:
                continue
            if syn_norm in norm_q:
                if canon not in seen:
                    seen.add(canon)
                    found.append(canon)
        out[dim] = found[:8]

    return out


def hints_to_acl_terms(hints: Dict[str, List[str]] | None) -> List[str]:
    """Convert detected hints to ACL dimension terms (for boosting).

    Returns a list like ["dept:SAFETY", "site:SITE_A", "trade:MEP"].
    """
    hints = hints or {}

    dept_prefix = env("ACL_DEPT_PREFIX", "dept:").strip() or "dept:"
    site_prefix = env("ACL_SITE_PREFIX", "site:").strip() or "site:"
    trade_prefix = env("ACL_TRADE_PREFIX", "trade:").strip() or "trade:"

    out: List[str] = []
    for d in (hints.get("departments") or [])[:6]:
        d2 = str(d or "").strip()
        if d2:
            out.append(f"{dept_prefix}{d2}")
    for s in (hints.get("sites") or [])[:6]:
        s2 = str(s or "").strip()
        if s2:
            out.append(f"{site_prefix}{s2}")
    for t in (hints.get("trades") or [])[:6]:
        t2 = str(t or "").strip()
        if t2:
            out.append(f"{trade_prefix}{t2}")

    # de-dup preserve order
    seen = set()
    uniq: List[str] = []
    for x in out:
        if x in seen:
            continue
        seen.add(x)
        uniq.append(x)

    return uniq
