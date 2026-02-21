import os, mimetypes
from src.ingest.parsers.tika_client import tika_extract
from src.ingest.parsers.upstage_dp_client import upstage_document_parse
from src.ingest.rules.project_resolver import resolve_project_id
from src.ingest.quality import decide_dp, choose_best_text, dp_available

DP_TEXT_KEYS = ("content","text","result","markdown","output")

def _dp_text(dp_out: dict | None) -> str:
    if not dp_out:
        return ""
    for k in DP_TEXT_KEYS:
        v = dp_out.get(k)
        if isinstance(v, str) and v.strip():
            return v
    # sometimes nested
    v = dp_out.get("data",{}).get("content") if isinstance(dp_out.get("data"), dict) else None
    return v or ""

def parse_file(path: str) -> dict:
    name = os.path.basename(path)
    mime, _ = mimetypes.guess_type(path)
    ext = os.path.splitext(name)[1].lower()

    tika = tika_extract(path)
    tika_text = tika.get("text","") or ""
    meta = tika.get("meta",{}) or {}

    # Project id is used for per-project extraction policy overrides
    project_id = resolve_project_id(path, name, meta)

    decision = decide_dp(path, ext, (mime or meta.get("Content-Type") or ""), tika_text, project_id=project_id)

    # Unsupported types: keep metadata only
    if decision.get("mode") == "unsupported":
        return {
            "filename": name,
            "project_id": project_id,
            "mime": mime or meta.get("Content-Type") or "",
            "tika_meta": meta,
            "dp_used": False,
            "dp_raw": None,
            "body": "",
            "parse_status": "unsupported",
            "extract_decision": decision
        }

    dp_out = None
    body = tika_text
    dp_used = False
    dp_attempted = False

    # Run DP either for fallback or optional AB test sample.
    ab = decision.get("ab_test") or {}
    run_dp = bool(decision.get("use_dp")) or bool(ab.get("sampled"))
    if run_dp and dp_available(project_id):
        dp_attempted = True
        try:
            dp_out = upstage_document_parse(path)
            dp_text = _dp_text(dp_out)
            if dp_text.strip():
                force_dp = ("always_dp_ext" in (decision.get("reasons") or []))
                bias_dp = float(ab.get("bias_dp", 0.02))
                min_gain = float(ab.get("min_gain", 0.05))
                choose_best = bool(ab.get("choose_best", True))

                comp = choose_best_text(tika_text, dp_text, bias_dp=bias_dp, min_gain=min_gain, force_dp=force_dp)

                # Persist comparison metrics/decision for auditability
                decision["compare"] = comp

                if force_dp:
                    body = dp_text
                    dp_used = True
                else:
                    # If this DP call is only for AB-test and choose_best=false, keep Tika as body.
                    if (not decision.get("use_dp")) and (ab.get("sampled")) and (not choose_best):
                        body = tika_text
                        dp_used = False
                    else:
                        body = dp_text if comp.get("selected") == "dp" else tika_text
                        dp_used = (comp.get("selected") == "dp")
            else:
                # dp returns empty -> fall back
                dp_used = False
        except Exception as e:
            # DP failure should not break ingest; fall back to Tika
            dp_out = {"error": str(e)}
            dp_used = False

    decision["dp_attempted"] = dp_attempted
    decision["dp_used"] = dp_used

    return {
        "filename": name,
        "project_id": project_id,
        "mime": mime or meta.get("Content-Type") or "",
        "tika_meta": meta,
        "dp_used": bool(dp_used),
        "dp_raw": dp_out,
        "body": body,
        "parse_status": "ok",
        "extract_decision": decision
    }
