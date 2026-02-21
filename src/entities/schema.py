KEY_PROP = {
    "Drawing": "drawing_no",
    "DrawingRevision": "rev_id",
    "ChangeOrder": "co_no",
    "NCR": "ncr_no",
    "RFI": "rfi_id",
    "Activity": "activity_id",
    "Subcontractor": "vendor_id",
    "Material": "material_id",
    "BIMElement": "elem_id",
}

def key_prop(label: str) -> str:
    return KEY_PROP.get(label, "key")
