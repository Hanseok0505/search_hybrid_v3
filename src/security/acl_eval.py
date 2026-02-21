from __future__ import annotations

from typing import Iterable, List

from src.common.config import env


def _uniq_keep(xs: Iterable[str]) -> List[str]:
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


def _prefixes() -> List[str]:
    """ACL dimension prefixes used for ABAC gating."""
    return [
        (env("ACL_DEPT_PREFIX", "dept:") or "dept:").strip(),
        (env("ACL_SITE_PREFIX", "site:") or "site:").strip(),
        (env("ACL_TRADE_PREFIX", "trade:") or "trade:").strip(),
        (env("ACL_VENDOR_PREFIX", "vendor:") or "vendor:").strip(),
        (env("ACL_CONTRACT_PREFIX", "contract:") or "contract:").strip(),
    ]


def is_permitted(doc_acl: List[str] | None, user_terms: List[str] | None, *, bypass: bool = False) -> bool:
    """Evaluate ACL permission for a document.

    Semantics (mirrors ES filter builder):
    - If bypass: allow.
    - If doc is public (ACL_PUBLIC_TERM): allow.
    - If doc ACL missing/empty:
        - allow only if ACL_MISSING_POLICY=public
    - Otherwise:
        - base allow: doc_acl intersects user_terms
        - ABAC dimension gating: for each prefix P, if doc has any term starting with P,
          require doc_terms(P) intersects user_terms(P).

    This gives AND semantics across dimensions (dept AND site AND vendor...), while
    keeping everything encoded in a single keyword array field.
    """
    if bypass:
        return True

    doc_acl_n = _uniq_keep(doc_acl or [])
    user_terms_n = _uniq_keep(user_terms or [])

    public_term = (env("ACL_PUBLIC_TERM", "public") or "public").strip()
    missing_policy = (env("ACL_MISSING_POLICY", "deny") or "deny").strip().lower()
    deny_prefix = (env("ACL_DENY_PREFIX", "deny:") or "deny:").strip()

    # Split allow vs deny terms in caller list (defensive)
    user_allow = [t for t in user_terms_n if not (deny_prefix and t.startswith(deny_prefix))]

    # Deny semantics: deny overrides allow, even if doc is public.
    if deny_prefix and doc_acl_n:
        is_anonymous = (len(user_allow) == 1 and user_allow[0] == public_term) or (not user_allow)
        deny_terms = []
        for t in user_allow:
            if t == public_term and not is_anonymous:
                continue
            deny_terms.append(f"{deny_prefix}{t}")
        doc_set0 = set(doc_acl_n)
        for dt in deny_terms:
            if dt in doc_set0:
                return False

    if public_term and public_term in set(doc_acl_n):
        return True

    if not doc_acl_n:
        return missing_policy == "public"

    doc_set = set(doc_acl_n)
    user_set = set(user_allow)

    if not (doc_set.intersection(user_set)):
        return False

    for p in [x for x in _prefixes() if x]:
        doc_terms_dim = [t for t in doc_acl_n if t.startswith(p)]
        if not doc_terms_dim:
            continue
        user_terms_dim = [t for t in user_allow if t.startswith(p)]
        if not user_terms_dim:
            return False
        if not (set(doc_terms_dim).intersection(set(user_terms_dim))):
            return False

    return True
