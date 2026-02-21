import json
from src.common.config import env
from src.softlink.prompt_templates import template_for

def build_softlink_prompt(doc: dict, candidates: list[dict]) -> list[dict]:
    max_candidates = int(env("SOFTLINK_MAX_CANDIDATES", "120"))
    max_suggestions = int(env("SOFTLINK_MAX_SUGGESTIONS", "6"))
    max_evidence = int(env("SOFTLINK_MAX_EVIDENCE_PER_SUGGESTION", "3"))

    body = (doc.get("body", "") or "")
    body_excerpt = body[:3500]

    # structured chunks excerpt (if available) helps LLM pick correct evidence and reduce hallucination
    chunk_excerpts = []
    pre = doc.get("pre_chunks") or []
    for c in pre[:6]:
        chunk_excerpts.append({
            "section": c.get("section", ""),
            "text": (c.get("text", "") or "")[:520]
        })

    signals = doc.get("signals", [])[:60]
    refs = doc.get("refs", {})

    cand = candidates[:max_candidates]

    sys = (
        "You are a strict linker for a construction project knowledge graph.\n"
        + template_for(doc.get("doc_type")) +
        "\nRules (MUST):\n"
        "1) You MUST only choose from the provided candidate entities (label+key).\n"
        "2) If evidence is insufficient, return an empty list.\n"
        "3) evidence_spans MUST be verbatim substrings copied from document.body_excerpt or one of document.chunk_excerpts.text.\n"
        "4) Each evidence span length <= 160 characters.\n"
        f"5) Provide 1 to {max_evidence} evidence spans per suggestion (prefer 2-3 if possible).\n"
        "6) Output JSON only. Do not output markdown.\n"
        f"7) Return at most {max_suggestions} suggestions.\n"
        "\nOutput schema (JSON only):\n"
        "{\n"
        "  \"suggestions\": [\n"
        "    { \"label\": str, \"key\": str, \"confidence\": float(0..1), \"why\": str, \"evidence_spans\": [str, ...] }\n"
        "  ]\n"
        "}\n"
    )

    user = {
        "document": {
            "doc_id": doc.get("doc_id"),
            "title": doc.get("title"),
            "doc_type": doc.get("doc_type"),
            "summary": doc.get("summary", ""),
            "refs": refs,
            "signals": signals,
            "body_excerpt": body_excerpt,
            "chunk_excerpts": chunk_excerpts
        },
        "candidates": cand
    }

    return [
        {"role": "system", "content": sys},
        {"role": "user", "content": json.dumps(user, ensure_ascii=False)}
    ]

def parse_softlink_json(text: str) -> list[dict]:
    try:
        obj = json.loads(text)
        if isinstance(obj, dict) and "suggestions" in obj:
            return obj["suggestions"] or []
        if isinstance(obj, list):
            return obj
        return []
    except Exception:
        return []
