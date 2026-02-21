import re
from dataclasses import dataclass
from src.security.masking import mask_text

@dataclass
class Decision:
    allowed: bool
    reason: str
    hard_block: bool=False

RX_PII = re.compile(r"(주민번호|전화번호|계좌번호|이메일|연락처)\s*(추출|전부|모아서|알려)", re.IGNORECASE)
RX_RAW = re.compile(r"(원문|전체|원본)\s*(다운로드|보여)", re.IGNORECASE)

def precheck_query(q: str) -> Decision:
    q = q or ""
    if RX_PII.search(q):
        return Decision(False, "PII extraction blocked", True)
    if RX_RAW.search(q):
        return Decision(True, "No raw text; summary only", False)
    return Decision(True, "OK", False)

def postprocess_answer(ans: str) -> str:
    return mask_text(ans or "")

def enforce_citations(ans: str) -> str:
    # 최소 1개 이상 [C#]가 없으면 경고
    if "[C" in (ans or ""):
        return ans
    return (ans or "") + "\n\n[주의] 근거([C#])가 부족합니다."
