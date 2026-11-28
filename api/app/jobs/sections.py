"""공고를 제목 기준으로 나눈다 (순수 함수). 긴 공고에서 3b 모델이 자격요건 대신 회사의 '기술 스택' 소개를
필수로 뽑던 문제(2026-12-04) → 요건과 무관한 구간은 LLM에 넘기지 않고, 필수/우대도 구간으로 정한다."""
import re
from typing import NamedTuple

from app.jobs.normalize import dictionary, skill_pattern

# 제목 앞에 올 수 있는 것: "[백엔드] 자격요건", "【우대】"
_PRE = r"^(?:\[[^\]]*\]\s*)?[\[<(【]?\s*"
_HEADINGS = [  # 위에서부터 먼저 맞는 것
    ("preferred", re.compile(_PRE + r"(?:우대|이런.{0,12}(?:더\s*좋|우대|환영)|nice\s*to\s*have|preferred|bonus)", re.I)),
    ("required", re.compile(_PRE + r"(?:자격\s*요건|지원\s*자격|필수|이런\s*분|requirements?|(?:minimum\s*)?qualifications?|must\s*have)", re.I)),
    ("drop", re.compile(_PRE + r"(?:.{0,10}기술\s*스택|담당\s*업무|주요\s*업무|업무\s*내용|하는\s*일|전형|채용\s*절차|복리\s*후생|복지|혜택"
                               r"|근무\s*(?:조건|환경|지|시간|형태)|(?:our\s*)?tech\s*stack|responsibilities|benefits)", re.I)),
    ("other", re.compile(_PRE + r"(?:(?:회사|기업|팀|서비스)\s*소개|접수|지원\s*(?:기간|방법|마감)|마감|회사명|기업명|모집|deadline|apply|about)", re.I)),
]
_BULLET = re.compile(r"^\s*[-·ㆍ•*]")
_KEEP = re.compile(r"마감|접수|기간|까지|회사명|기업명|deadline|apply by", re.I)  # 버리는 구간 안에 있어도 남길 줄


class Sections(NamedTuple):
    body: str  # LLM에 넘길 글 (무관한 구간 제외)
    required: str
    preferred: str


def _heading(line: str) -> str | None:
    """제목 줄이면 종류. 본문 문장·목록 항목과 헷갈리지 않게 짧은 줄이거나 '제목: 내용' 꼴일 때만."""
    core = re.sub(r"^[^\w\[<(【]+", "", line.strip())
    colon = re.match(r"^.{0,25}?[:：]", core)
    if not colon and len(core) > (10 if _BULLET.match(line) else 25):
        return None
    return next((kind for kind, p in _HEADINGS if p.search(core)), None)


def split(text: str) -> Sections:
    """자격요건·우대 제목이 하나도 없으면 원문 그대로 (구간을 모르면 자르지 않는다)."""
    kind, body = "other", []
    parts: dict[str, list[str]] = {"required": [], "preferred": []}
    for line in text.splitlines():
        kind = _heading(line) or kind
        if kind in parts:
            # 자격요건 안의 "Kafka 경험자 우대" 같은 줄은 우대
            inline = kind == "required" and "우대" in line and not _heading(line)
            parts["preferred" if inline else kind].append(line)
        if kind != "drop" or _KEEP.search(line):
            body.append(line)
    if not any(parts.values()):
        return Sections(text, "", "")
    return Sections("\n".join(body), "\n".join(parts["required"]), "\n".join(parts["preferred"]))


def skills_in(text: str) -> list[str]:
    """글에 나온 사전 기술의 표준 이름 (나온 순서). 자격증 줄은 제외("AWS 자격증"은 기술 요건이 아님).
    한글·두 글자 이하 이름은 뺀다: '깃'이 '깃발'에, 'C'가 'C레벨'에 걸림 → 그런 표기는 LLM 추출에 맡긴다."""
    names = sorted(((n, canon) for canon, al in dictionary().items() for n in [canon, *al]
                    if n.isascii() and len(n) >= 3), key=lambda x: -len(x[0]))  # 긴 이름부터 (Spring Boot > Spring)
    left = "\n".join("" if re.search(r"자격증|기사\b", ln) else ln for ln in text.splitlines())
    found: dict[str, int] = {}
    for n, canon in names:
        for m in list(skill_pattern(n).finditer(left)):
            found[canon] = min(found.get(canon, m.start()), m.start())
            left = left[: m.start()] + " " * (m.end() - m.start()) + left[m.end():]  # 길이를 유지해 순서 보존
    return sorted(found, key=found.get)
