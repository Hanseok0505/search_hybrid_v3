import os, re, hashlib
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from src.common.policy_loader import load_yaml_with_project_override

DEFAULT_POLICY_PATH = "config/extraction_policy.yaml"

@dataclass
class TextMetrics:
    text_len: int
    non_ws_len: int
    ws_ratio: float
    control_ratio: float
    replacement_ratio: float
    alpha_num_ratio: float
    line_count: int
    avg_line_len: float
    pipe_count: int
    tab_count: int
    score: float

def _safe_div(a: float, b: float) -> float:
    return a / b if b else 0.0

def compute_metrics(text: str) -> TextMetrics:
    s = text or ""
    n = len(s)
    non_ws = sum(1 for c in s if not c.isspace())
    ws_ratio = 1.0 - _safe_div(non_ws, n)

    # control chars excluding common whitespace controls
    control = sum(1 for c in s if (ord(c) < 32 and c not in ("\n","\r","\t")) or (0x7f <= ord(c) <= 0x9f))
    control_ratio = _safe_div(control, n)

    # replacement char (�) often indicates decoding issues
    replacement = s.count("\uFFFD") + s.count("�")
    replacement_ratio = _safe_div(replacement, n)

    # alpha/num ratio as a weak "readability" proxy
    alpha_num = sum(1 for c in s if c.isalnum())
    alpha_num_ratio = _safe_div(alpha_num, non_ws)

    lines = s.splitlines()
    line_count = max(1, len(lines))
    avg_line_len = _safe_div(sum(len(x) for x in lines), line_count)

    pipe_count = s.count("|")
    tab_count = s.count("\t")

    # heuristic score in [0..1]
    # reward: non_ws_len, alpha_num_ratio; penalize: control/replacement, extremely high ws_ratio
    len_score = min(1.0, non_ws / 1500.0)  # saturates at ~1500 non-ws chars
    pen = (control_ratio * 8.0) + (replacement_ratio * 12.0) + max(0.0, ws_ratio - 0.45) * 2.0
    base = (0.55 * len_score) + (0.45 * min(1.0, alpha_num_ratio / 0.65))
    score = max(0.0, min(1.0, base - pen))

    return TextMetrics(
        text_len=n,
        non_ws_len=non_ws,
        ws_ratio=ws_ratio,
        control_ratio=control_ratio,
        replacement_ratio=replacement_ratio,
        alpha_num_ratio=alpha_num_ratio,
        line_count=line_count,
        avg_line_len=avg_line_len,
        pipe_count=pipe_count,
        tab_count=tab_count,
        score=score
    )

def load_policy(project_id: str | None = None) -> Dict[str, Any]:
    path = os.getenv("EXTRACTION_POLICY_PATH", DEFAULT_POLICY_PATH)
    return load_yaml_with_project_override(path, project_id)

def dp_available_for_policy(pol: Dict[str, Any]) -> bool:
    """Whether Upstage DP is available (key present) and enabled by policy."""
    key = os.getenv("UPSTAGE_API_KEY", "").strip()
    if not key or key.upper().startswith("YOUR_"):
        return False
    return bool((pol.get("dp", {}) or {}).get("enabled", True))


def dp_available(project_id: str | None = None) -> bool:
    pol = load_policy(project_id)
    return dp_available_for_policy(pol)

def _file_mb(path: str) -> float:
    try:
        return os.path.getsize(path) / (1024*1024)
    except Exception:
        return 0.0

def _ab_conf(pol: Dict[str, Any]) -> Dict[str, Any]:
    dp_pol = pol.get("dp", {}) or {}
    ab = dp_pol.get("ab_test", {}) or {}
    return {
        "enabled": bool(ab.get("enabled", False)),
        "sample_rate": float(ab.get("sample_rate", 0.0) or 0.0),
        "choose_best": bool(ab.get("choose_best", True)),
        "min_gain": float(ab.get("min_gain", 0.05) or 0.05),
        "bias_dp": float(ab.get("bias_dp", 0.02) or 0.02),
    }

def should_ab_test(path: str, pol: Dict[str, Any]) -> bool:
    ab = _ab_conf(pol)
    if not ab["enabled"]:
        return False
    if not dp_available_for_policy(pol):
        return False
    rate = max(0.0, min(1.0, float(ab["sample_rate"])))
    if rate <= 0.0:
        return False
    h = hashlib.md5((path or "").encode("utf-8")).hexdigest()
    v = int(h[:8], 16) / float(16**8)  # [0,1)
    return v < rate

def choose_best_text(tika_text: str, dp_text: str, bias_dp: float = 0.02, min_gain: float = 0.05, force_dp: bool = False):
    tika_m = compute_metrics(tika_text)
    dp_m = compute_metrics(dp_text)

    selected = "tika"
    reason = "tika_default"
    if (dp_text or "").strip():
        if force_dp:
            selected = "dp"
            reason = "force_dp"
        else:
            dp_adj = dp_m.score + bias_dp
            if dp_adj >= tika_m.score + min_gain and dp_m.non_ws_len >= max(120, int(tika_m.non_ws_len * 0.5)):
                selected = "dp"
                reason = "dp_higher_score"
            elif dp_m.non_ws_len > tika_m.non_ws_len * 1.3 and dp_m.score >= max(0.0, tika_m.score - 0.03):
                selected = "dp"
                reason = "dp_much_longer"
            elif dp_m.score >= 0.60 and tika_m.score < 0.40:
                selected = "dp"
                reason = "dp_good_tika_bad"

    return {
        "selected": selected,
        "reason": reason,
        "tika_metrics": tika_m.__dict__,
        "dp_metrics": dp_m.__dict__,
    }

def decide_dp(path: str, ext: str, mime: str, tika_text: str, project_id: str | None = None) -> Dict[str, Any]:
    pol = load_policy(project_id)
    reasons: List[str] = []

    ext = (ext or "").lower()
    always_dp = set((pol.get("always_dp_ext") or []))
    unsupported = set((pol.get("unsupported_ext") or []))

    tika_metrics = compute_metrics(tika_text)

    if ext in unsupported:
        return {
            "use_dp": False,
            "mode": "unsupported",
            "reasons": ["unsupported_ext"],
            "metrics": tika_metrics.__dict__,
            "ab_test": {**_ab_conf(pol), "sampled": False}
        }

    # DP availability + size guard
    dp_pol = pol.get("dp", {}) or {}
    max_mb = float(dp_pol.get("max_file_mb", 25))
    size_mb = _file_mb(path)
    if size_mb > max_mb:
        return {
            "use_dp": False,
            "mode": "tika_only",
            "reasons": [f"dp_max_file_mb_exceeded:{size_mb:.1f}>{max_mb}"],
            "metrics": tika_metrics.__dict__,
            "ab_test": {**_ab_conf(pol), "sampled": False}
        }

    sampled = should_ab_test(path, pol)

    if ext in always_dp:
        reasons.append("always_dp_ext")
        return {
            "use_dp": dp_available_for_policy(pol),
            "mode": "dp_fallback",
            "reasons": reasons,
            "metrics": tika_metrics.__dict__,
            "ab_test": {**_ab_conf(pol), "sampled": sampled}
        }

    if ext == ".pdf" or (mime or "").lower().startswith("application/pdf"):
        pdf = pol.get("pdf", {}) or {}
        min_chars = int(pdf.get("min_chars", 300))
        min_score = float(pdf.get("min_score", 0.35))
        max_ctrl = float(pdf.get("max_control_ratio", 0.02))
        max_rep = float(pdf.get("max_replacement_ratio", 0.01))
        tbl = pdf.get("table_heavy", {}) or {}
        pipe_thr = int(tbl.get("pipe_count", 50))
        tab_thr = int(tbl.get("tab_count", 200))

        if tika_metrics.non_ws_len < min_chars:
            reasons.append(f"pdf_low_chars:{tika_metrics.non_ws_len}<{min_chars}")
        if tika_metrics.score < min_score:
            reasons.append(f"pdf_low_score:{tika_metrics.score:.2f}<{min_score}")
        if tika_metrics.control_ratio > max_ctrl:
            reasons.append(f"pdf_control_ratio:{tika_metrics.control_ratio:.3f}>{max_ctrl}")
        if tika_metrics.replacement_ratio > max_rep:
            reasons.append(f"pdf_replacement_ratio:{tika_metrics.replacement_ratio:.3f}>{max_rep}")
        if tika_metrics.pipe_count > pipe_thr or tika_metrics.tab_count > tab_thr:
            reasons.append("pdf_table_heavy")

        use_dp = (len(reasons) > 0 and dp_available_for_policy(pol))
        return {
            "use_dp": bool(use_dp),
            "mode": "dp_fallback" if reasons else "tika_only",
            "reasons": reasons,
            "metrics": tika_metrics.__dict__,
            "ab_test": {**_ab_conf(pol), "sampled": sampled}
        }

    gen = pol.get("generic", {}) or {}
    min_chars = int(gen.get("min_chars", 120))
    min_score = float(gen.get("min_score", 0.25))

    if tika_metrics.non_ws_len < min_chars:
        reasons.append(f"generic_low_chars:{tika_metrics.non_ws_len}<{min_chars}")
    if tika_metrics.score < min_score:
        reasons.append(f"generic_low_score:{tika_metrics.score:.2f}<{min_score}")

    use_dp = (len(reasons) > 0 and dp_available_for_policy(pol))
    return {
        "use_dp": bool(use_dp),
        "mode": "dp_fallback" if reasons else "tika_only",
        "reasons": reasons,
        "metrics": tika_metrics.__dict__,
        "ab_test": {**_ab_conf(pol), "sampled": sampled}
    }
