from __future__ import annotations

import os
import re
from functools import lru_cache
from typing import Any, Dict, List, Optional

import yaml

from src.common.config import env
from src.common.term_catalog import canonicalize_list


def _uniq_keep(xs: List[str]) -> List[str]:
    out: List[str] = []
    seen = set()
    for x in xs or []:
        s = str(x or "").strip()
        if not s:
            continue
        if s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out


def _split_list(v: Any) -> List[str]:
    if v is None:
        return []
    if isinstance(v, list):
        return _uniq_keep([str(x) for x in v if str(x).strip()])
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return []
        parts = [p.strip() for p in s.replace(";", ",").split(",") if p.strip()]
        return _uniq_keep(parts)
    s = str(v).strip()
    return [s] if s else []


@lru_cache(maxsize=1)
def _rules() -> Dict[str, Any]:
    """Load ABAC resolver rules."""
    path = env("ABAC_RULES_PATH", "config/abac_rules.yaml")
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
                if isinstance(data, dict):
                    return data
    except Exception:
        pass
    return {"defaults": {"sites": [], "trades": [], "vendors": [], "contracts": []}, "rules": []}


def resolve_abac_attrs(source_path: str, filename: str, tika_meta: Optional[dict] = None) -> Dict[str, List[str]]:
    """Resolve ABAC attributes for a document.

    Priority:
    1) upstream metadata keys in tika_meta
    2) regex rules over (source_path + filename)
    3) defaults

    Supported keys (metadata):
      - sites/site/site_id/site_ids
      - trades/trade/trade_id/trade_ids
      - vendors/vendor/vendor_id/vendor_ids
      - contracts/contract/contract_id/contract_ids
    """
    tika_meta = tika_meta or {}

    # 1) metadata
    sites = _split_list(tika_meta.get("sites") or tika_meta.get("site") or tika_meta.get("site_id") or tika_meta.get("site_ids"))
    trades = _split_list(tika_meta.get("trades") or tika_meta.get("trade") or tika_meta.get("trade_id") or tika_meta.get("trade_ids"))
    vendors = _split_list(tika_meta.get("vendors") or tika_meta.get("vendor") or tika_meta.get("vendor_id") or tika_meta.get("vendor_ids"))
    contracts = _split_list(tika_meta.get("contracts") or tika_meta.get("contract") or tika_meta.get("contract_id") or tika_meta.get("contract_ids"))

    # 2) rule-based
    data = _rules()
    rules = data.get("rules") or []
    hay = f"{source_path}\n{filename}".strip()
    r_sites: List[str] = []
    r_trades: List[str] = []
    r_vendors: List[str] = []
    r_contracts: List[str] = []

    for r in rules:
        if not isinstance(r, dict):
            continue
        pat = str(r.get("match") or "").strip()
        if not pat:
            continue
        matched = False
        try:
            matched = bool(re.search(pat, hay))
        except re.error:
            matched = pat in hay
        if not matched:
            continue
        r_sites.extend(_split_list(r.get("sites") or r.get("site")))
        r_trades.extend(_split_list(r.get("trades") or r.get("trade")))
        r_vendors.extend(_split_list(r.get("vendors") or r.get("vendor")))
        r_contracts.extend(_split_list(r.get("contracts") or r.get("contract")))

    sites = _uniq_keep([*sites, *r_sites])
    trades = _uniq_keep([*trades, *r_trades])
    vendors = _uniq_keep([*vendors, *r_vendors])
    contracts = _uniq_keep([*contracts, *r_contracts])

    # Canonicalize common dimensions so ACL terms are stable.
    sites = _uniq_keep(canonicalize_list("sites", sites))
    trades = _uniq_keep(canonicalize_list("trades", trades))

    # 3) defaults
    defaults = data.get("defaults") or {}
    if not sites:
        sites = _split_list(defaults.get("sites") or defaults.get("site"))
    if not trades:
        trades = _split_list(defaults.get("trades") or defaults.get("trade"))
    if not vendors:
        vendors = _split_list(defaults.get("vendors") or defaults.get("vendor"))
    if not contracts:
        contracts = _split_list(defaults.get("contracts") or defaults.get("contract"))

    return {
        "sites": _uniq_keep(canonicalize_list("sites", sites)),
        "trades": _uniq_keep(canonicalize_list("trades", trades)),
        "vendors": _uniq_keep(vendors),
        "contracts": _uniq_keep(contracts),
    }


def abac_terms(attrs: Dict[str, List[str]]) -> List[str]:
    """Convert ABAC attribute values to ACL terms."""
    attrs = attrs or {}
    site_prefix = env("ACL_SITE_PREFIX", "site:").strip() or "site:"
    trade_prefix = env("ACL_TRADE_PREFIX", "trade:").strip() or "trade:"
    vendor_prefix = env("ACL_VENDOR_PREFIX", "vendor:").strip() or "vendor:"
    contract_prefix = env("ACL_CONTRACT_PREFIX", "contract:").strip() or "contract:"

    out: List[str] = []
    out.extend([f"{site_prefix}{s}" for s in _uniq_keep(attrs.get("sites") or [])])
    out.extend([f"{trade_prefix}{t}" for t in _uniq_keep(attrs.get("trades") or [])])
    out.extend([f"{vendor_prefix}{v}" for v in _uniq_keep(attrs.get("vendors") or [])])
    out.extend([f"{contract_prefix}{c}" for c in _uniq_keep(attrs.get("contracts") or [])])
    return _uniq_keep(out)
