"""경력 연차 비교: 공고의 요구 경력(원문에서 정규식) vs 내 경력(data/career.yaml). 계산은 전부 함수 — LLM 안 씀.

내 경력은 이력서에서 자동으로 뽑지 않고 직접 적는다. 아르바이트 같은 무관한 경력까지 합산되면
연차가 부풀려지기 때문 (무엇을 경력으로 칠지는 사람이 정한다). 형식:

    # 개발 관련 경력만. 없으면 빈 목록 [] = 신입
    - company: 회사명
      start: 2024-03
      end: 2024-08      # 재직 중이면 이 줄을 지운다
"""
import logging
import re
from datetime import date
from pathlib import Path

import yaml

from app import config

log = logging.getLogger("uvicorn.error")

# "경력 3년 이상", "경력 3~5년", "개발 경험 3년 이상", "경력직 채용, 3년 이상", "Java 개발 3년 이상"
_AFTER = re.compile(r"(?:경력|경험)(?:직|자)?[^\d\n]{0,8}(\d{1,2})\s*(?:~\s*\d{1,2}\s*)?년|개발\s*(\d{1,2})\s*년\s*이상")
# "3년 이상 경력", "3년 이상의 개발 경험", "3~5년 경력", "3년차 이상"  ((?<!\d): "2023년"의 "23년"에 걸리지 않게)
_BEFORE = re.compile(r"(?<!\d)(\d{1,2})\s*(?:~\s*\d{1,2}\s*)?년\s*(?:(?:이상|↑|\+)\s*의?\s*(?:[가-힣A-Za-z/]+\s+){0,3})?(?:경력|경험)"
                     r"|(?<!\d)(\d{1,2})\s*년\s*차")
_NONE = re.compile(r"신입(?![은는]?\s*(?:지원\s*)?(?:불가|제외))|경력\s*무관")


def required_years(text: str) -> tuple[int | None, str | None]:
    """공고 원문 → (최소 요구 연차, 원문 일부). 신입·경력무관은 0, 언급이 없으면 (None, None).
    여러 개면 가장 작은 값 — 한 공고에 직무가 여럿일 때 과하게 막지 않도록."""
    found = [(int(m.group(1) or m.group(2)), m.group(0)) for m in _AFTER.finditer(text)]
    found += [(int(m.group(1) or m.group(2)), m.group(0)) for m in _BEFORE.finditer(text)]
    found += [(0, m.group(0)) for m in _NONE.finditer(text)]
    if not found:
        return None, None
    years, raw = min(found, key=lambda f: f[0])
    return years, re.sub(r"\s+", " ", raw).strip()


def _month(v) -> tuple[int, int]:
    """2024-03 / 2024.03 / 2024-03-15(yaml이 date로 읽음) → (2024, 3)."""
    if isinstance(v, date):
        return v.year, v.month
    y, m = re.match(r"(\d{4})\D+(\d{1,2})", str(v)).groups()
    return int(y), int(m)


def _last_month(today: date) -> tuple[int, int]:
    """재직 중인 경력은 지난달까지 센다 (이번 달은 아직 다 채우지 않음)."""
    return (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)


def career_months(entries: list[dict], today: date) -> int:
    """경력 개월 수. 기간이 겹치면 한 번만 센다(달 단위 집합). 끝 달 포함, 재직 중이면 지난달까지."""
    months: set[tuple[int, int]] = set()
    for e in entries:
        y, m = _month(e["start"])
        end = _month(e["end"]) if e.get("end") else _last_month(today)
        while (y, m) <= end:
            months.add((y, m))
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return len(months)


def load_career() -> list[dict] | None:
    """None = 파일 없음(아직 입력 안 함) — 빈 목록(신입)과 구분한다."""
    p = Path(config.CAREER_FILE)
    if not p.exists():
        return None
    return yaml.safe_load(p.read_text(encoding="utf-8")) or []


def career_ratio(required_years_: int, months: int) -> float | None:
    """경력 충족 정도 0~1 (부분 점수). 신입·경력무관(0년)이면 None → 점수 항목에 넣지 않음 (충족했다고 점수를 올리지 않게)."""
    if required_years_ <= 0:
        return None
    return round(min(1.0, months / (required_years_ * 12)), 2)


def check_career(text: str, today: date) -> tuple[str | None, float | None]:
    """(리포트에 넣을 한 줄, 점수용 충족 정도). 공고에 경력 언급이 없으면 (None, None).
    내 경력을 아직 입력하지 않았거나 형식이 틀리면 점수에는 넣지 않는다 (None)."""
    years, raw = required_years(text)
    if years is None:
        return None, None
    req = "신입·경력무관" if years == 0 else f"{years}년 이상"
    head = f"- 경력: 요구 {req} (원문: \"{raw}\")"
    try:
        entries = load_career()
    except Exception as e:  # yaml 문법 오류 등 — 리포트 전체를 막지 않는다
        log.warning("career.yaml 읽기 실패: %s", type(e).__name__)
        return head + " / ⚠️ data/career.yaml 형식 오류 (점수 제외)", None
    if entries is None:
        return head + " / 내 경력 미입력 (data/career.yaml, 점수 제외)", None
    try:
        months = career_months(entries, today)
    except Exception as e:
        log.warning("career.yaml 항목 오류: %s", type(e).__name__)
        return head + " / ⚠️ data/career.yaml 항목 형식 오류 (start: 2024-03, 점수 제외)", None
    mine = f"{months // 12}년 {months % 12}개월" if months else "없음(신입)"
    ok = "✅ 충족" if months >= years * 12 else "⚠️ 요구보다 짧음"
    return f"{head} / 내 개발 경력 {mine} → {ok}", career_ratio(years, months)
