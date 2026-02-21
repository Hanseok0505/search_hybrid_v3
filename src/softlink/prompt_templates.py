from __future__ import annotations
from typing import Optional

def template_for(doc_type: Optional[str]) -> str:
    dt = (doc_type or "unknown").strip().lower()

    # 템플릿은 "무엇을 링크로 보고, 어떤 근거를 요구하는지"를 문서 유형별로 가이드한다.
    templates = {
        "weekly_report": (
            "This is a weekly progress/report document.\n"
            "- Prefer linking to: Activity (공정/작업), Drawing (도면번호/Rev), ChangeOrder (설계변경/CO), NCR (부적합), RFI (질의), Subcontractor/Vendor (협력사).\n"
            "- If the report mentions delays, issues, or rework, try to link the referenced codes (CO-/NCR-/RFI-/ACT- or drawing like S-102).\n"
            "- Only suggest links that are clearly referenced in the evidence.\n"
        ),
        "meeting_minutes": (
            "This is meeting minutes.\n"
            "- Prefer linking to: RFI, NCR, Activity, Drawing, ChangeOrder, Subcontractor/Vendor.\n"
            "- Action items often reference ACT- codes or discipline drawings; link only if the ID/code appears in evidence.\n"
        ),
        "rfi": (
            "This is an RFI (Request for Information).\n"
            "- Prefer linking to: RFI (itself), Drawing/Revision, Activity, ChangeOrder.\n"
            "- If a drawing number is referenced, link the Drawing candidate.\n"
        ),
        "ncr": (
            "This is an NCR (Nonconformance Report).\n"
            "- Prefer linking to: NCR (itself), Activity, Material, Drawing/Revision, Subcontractor/Vendor.\n"
            "- If rework/defect references are present, link only when IDs/codes appear.\n"
        ),
        "change_order": (
            "This is a Change Order / variation.\n"
            "- Prefer linking to: ChangeOrder, Drawing/Revision, Activity.\n"
            "- Link the CO number if present, and drawings explicitly referenced.\n"
        ),
        "schedule": (
            "This is a schedule / planning document.\n"
            "- Prefer linking to: Activity.\n"
            "- If only generic schedule talk exists without explicit IDs, return empty.\n"
        ),
        "boq": (
            "This is a BOQ / quantity & cost document.\n"
            "- Prefer linking to: Material, Subcontractor/Vendor, Drawing.\n"
            "- Require explicit item codes/specs or drawing references.\n"
        ),
        "drawing": (
            "This is a drawing-related document.\n"
            "- Prefer linking to: Drawing and DrawingRevision (if Rev is present).\n"
            "- Require explicit drawing number (e.g., S-102) and optionally revision evidence.\n"
        ),
    }

    return templates.get(dt, (
        "This is a construction project document.\n"
        "- Prefer linking to explicit IDs: Drawing (e.g., S-102), ChangeOrder (CO-YYYY-N), NCR-YYYY-N, RFI-YYYY-N, Activity (ACT-...).\n"
        "- Only suggest links when the ID/code appears in evidence.\n"
    ))
