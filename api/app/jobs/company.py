"""회사명: LLM 결과를 함수로 정리·검증하고, 못 뽑았으면 원문에서 정규식으로 보완한다.

측정(2026-12-03, qwen2.5:3b): "[데모컴퍼니] 백엔드 개발자" → null, "(주)데모컴퍼니" → "주)데모컴퍼니"(괄호 잘림),
"㈜데모컴퍼니"·"주식회사 데모컴퍼니"는 법인 표기가 붙은 채로 나옴 → 같은 회사가 통계에서 따로 잡힘.
"""
import re

# 법인 표기 — 떼고 이름만 남긴다 (통계에서 같은 회사로 묶이게)
_LEGAL = re.compile(r"\(?\s*주\s*\)|㈜|주식회사|\(\s*유\s*\)|㈲|유한회사|\(\s*재\s*\)|재단법인|\(\s*사\s*\)|사단법인")
_NAME = r"([가-힣A-Za-z0-9&.\-]+(?:\s[A-Za-z0-9&.\-]+)*)"  # 한글 이름은 한 단어, 영문은 띄어쓰기 허용(Line Plus)
_LABEL = re.compile(r"(?:회사명|기업명|회사\s*이름)\s*[:：]?\s*" + _NAME)
_CORP = re.compile(r"(?:\(\s*주\s*\)|㈜|주식회사)\s*" + _NAME + r"|" + _NAME + r"\s*(?:\(\s*주\s*\)|㈜)")
_BRACKET = re.compile(r"^\s*\[([^\]\n]{2,20})\]")
# 대괄호 안이 회사명이 아닌 경우 ([모집 부문], [신입], [채용] ...)
_NOT_COMPANY = re.compile(r"모집|채용|부문|경력|신입|정규직|계약직|인턴|공고|마감|급구|긴급|우대|자격|업무|직무|담당|근무")


def _squash(s: str) -> str:
    return re.sub(r"\s+", "", s)


def clean(name: str | None) -> str | None:
    """법인 표기·괄호 잔여물을 떼고 이름만. 남는 게 없으면 None."""
    if not name:
        return None
    s = _LEGAL.sub(" ", name)
    s = re.sub(r"^[\s()\[\]:：·-]+|[\s()\[\]:：·-]+$", "", s)
    return re.sub(r"\s+", " ", s) or None


def from_text(text: str) -> str | None:
    """원문에서 회사명 찾기: '회사명: OO' 줄 → (주)OO / OO(주) → 첫 줄의 [OO]."""
    if m := _LABEL.search(text):
        return clean(m.group(1))
    if m := _CORP.search(text):
        return clean(m.group(1) or m.group(2))
    first = next((ln for ln in text.splitlines() if ln.strip()), "")
    if (m := _BRACKET.match(first)) and not _NOT_COMPANY.search(m.group(1)):
        return clean(m.group(1))
    return None


def resolve(llm_name: str | None, text: str) -> str | None:
    """LLM 결과를 정리해서 원문에 있으면 사용, 없거나 지어낸 이름이면 원문 정규식으로 보완."""
    name = clean(llm_name)
    if name and _squash(name) in _squash(text):
        return name
    return from_text(text)
