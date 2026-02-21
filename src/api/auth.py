import jwt
from fastapi import HTTPException
from src.common.config import env, env_bool
from src.common.term_catalog import canonicalize_list


def _uniq_keep(xs: list[str]) -> list[str]:
    out: list[str] = []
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


def decode_token(auth: str | None):
    if not auth:
        if env_bool("JWT_REQUIRED", "false"):
            raise HTTPException(401, "Missing Authorization")
        return None
    if not auth.lower().startswith("bearer "):
        raise HTTPException(401, "Invalid Authorization")
    token = auth.split(" ", 1)[1].strip()
    return jwt.decode(
        token,
        env("JWT_SECRET"),
        algorithms=[env("JWT_ALG", "HS256")],
        options={"verify_aud": False, "verify_iss": False},
    )


def acl_terms_from_claims(claims: dict | None):
    """Return ACL match terms derived from auth claims.

    Supports Department-based ACL and light ABAC dimensions by encoding terms in `doc.acl`.

    Term prefixes (configurable):
      - dept: (ACL_DEPT_PREFIX)
      - site: (ACL_SITE_PREFIX)
      - trade: (ACL_TRADE_PREFIX)
      - vendor: (ACL_VENDOR_PREFIX)
      - contract: (ACL_CONTRACT_PREFIX)

    Claims (configurable keys) are mapped to prefixed terms.

    Notes
    - This function only *builds* the caller's terms. Enforcement semantics are implemented
      in the ES filter builder (and mirrored in Neo4j graph augmentation queries).
    """

    def _claim_list(key: str, fallbacks: list[str] | None = None) -> list[str]:
        if not claims:
            return []
        v = claims.get(key)
        if (v is None or v == "" or v == []) and fallbacks:
            for fk in fallbacks:
                v = claims.get(fk)
                if v is not None and v != "" and v != []:
                    break
        if v is None:
            return []
        if isinstance(v, str):
            parts = [p.strip() for p in v.replace(";", ",").split(",") if p.strip()]
            return _uniq_keep(parts)
        if isinstance(v, list):
            return _uniq_keep([str(x).strip() for x in v if str(x).strip()])
        s = str(v).strip()
        return [s] if s else []

    public_term = env("ACL_PUBLIC_TERM", "public").strip() or "public"

    dept_prefix = env("ACL_DEPT_PREFIX", "dept:").strip() or "dept:"
    site_prefix = env("ACL_SITE_PREFIX", "site:").strip() or "site:"
    trade_prefix = env("ACL_TRADE_PREFIX", "trade:").strip() or "trade:"
    vendor_prefix = env("ACL_VENDOR_PREFIX", "vendor:").strip() or "vendor:"
    contract_prefix = env("ACL_CONTRACT_PREFIX", "contract:").strip() or "contract:"

    dept_claim_key = env("ACL_CLAIM_DEPARTMENTS_KEY", "departments").strip() or "departments"
    site_claim_key = env("ACL_CLAIM_SITES_KEY", "sites").strip() or "sites"
    trade_claim_key = env("ACL_CLAIM_TRADES_KEY", "trades").strip() or "trades"
    vendor_claim_key = env("ACL_CLAIM_VENDORS_KEY", "vendors").strip() or "vendors"
    contract_claim_key = env("ACL_CLAIM_CONTRACTS_KEY", "contracts").strip() or "contracts"
    extra_claim_key = env("ACL_CLAIM_EXTRA_TERMS_KEY", "acl_terms").strip() or "acl_terms"

    if not claims:
        # anonymous: only public docs
        return [public_term]

    roles = _claim_list("roles")
    groups = _claim_list("groups")
    sub = str(claims.get("sub", "anon") or "anon")

    depts = canonicalize_list("departments", _claim_list(dept_claim_key, ["dept", "department", "dept_ids"]))
    sites = canonicalize_list("sites", _claim_list(site_claim_key, ["site", "site_id", "site_ids"]))
    trades = canonicalize_list("trades", _claim_list(trade_claim_key, ["trade", "trade_id", "trade_ids"]))
    vendors = _claim_list(vendor_claim_key, ["vendor", "vendor_id", "vendor_ids"])
    contracts = _claim_list(contract_claim_key, ["contract", "contract_id", "contract_ids"])
    extra_terms = _claim_list(extra_claim_key)

    terms: list[str] = []

    # Always include public term so public docs are visible.
    terms.append(public_term)

    # ABAC dimensions
    terms.extend([f"{dept_prefix}{d}" for d in depts])
    terms.extend([f"{site_prefix}{s}" for s in sites])
    terms.extend([f"{trade_prefix}{t}" for t in trades])
    terms.extend([f"{vendor_prefix}{v}" for v in vendors])
    terms.extend([f"{contract_prefix}{c}" for c in contracts])

    # Principal terms (legacy)
    terms.extend([f"role:{r}" for r in roles])
    terms.extend([f"group:{g}" for g in groups])
    terms.append(f"user:{sub}")

    # Optional extra allow terms
    terms.extend(extra_terms)

    max_terms = int(env("ACL_TERMS_MAX", "200"))
    return _uniq_keep(terms)[:max_terms]


def tenant_project_from_claims(claims: dict | None):
    if not claims:
        return env("TENANT_ID"), None
    return claims.get("tenant_id", env("TENANT_ID")), claims.get("projects")


def acl_bypass_from_claims(claims: dict | None) -> bool:
    """Whether to bypass ACL checks.

    Use with care. Intended for super-admin support accounts.
    """
    if not claims:
        return False
    roles = set([str(x) for x in (claims.get("roles", []) or [])])
    bypass = set([x.strip() for x in env("ACL_BYPASS_ROLES", "admin").split(",") if x.strip()])
    return bool(roles.intersection(bypass))
