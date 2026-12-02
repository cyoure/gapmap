"""점수·공부 순서 계산. LLM 없이 순수 함수로 — 같은 입력이면 항상 같은 결과."""
from datetime import date

from app.gap.schema import HAVE, SkillGap

REQUIRED_WEIGHT = 2  # 필수 기술 1개 = 우대 기술 2개만큼의 비중
PREFERRED_WEIGHT = 1


def calc_match_score(required: list[float], preferred: list[float]) -> float | None:
    """각 리스트는 항목별 충족 정도: 보유 여부(True/False) 또는 0~1 부분 점수(경력 4년/요구 5년 = 0.8).
    가중 평균을 0~100점으로. 항목이 하나도 없으면 None."""
    total = REQUIRED_WEIGHT * len(required) + PREFERRED_WEIGHT * len(preferred)
    if total == 0:
        return None
    got = REQUIRED_WEIGHT * sum(required) + PREFERRED_WEIGHT * sum(preferred)
    return round(got / total * 100, 1)


def gap_score(gaps: list[SkillGap], career_ratio: float | None, newly_have: set[str] = frozenset()) -> float | None:
    """기술별 판정 + 경력 충족 정도 → 매칭 점수. 리포트와 에이전트 도구가 같은 식을 쓰도록 한 곳에만 둔다.
    경력 요건은 필수 항목 1개(부분 점수)로 친다. newly_have: 에이전트가 새로 근거를 확인한 기술."""
    have = lambda g: g.status == HAVE or g.name in newly_have  # noqa: E731
    career = [career_ratio] if career_ratio is not None else []
    return calc_match_score([have(g) for g in gaps if g.kind == "required"] + career,
                            [have(g) for g in gaps if g.kind == "preferred"])


def study_order(required_missing: list[str], preferred_missing: list[str]) -> list[str]:
    """필수 먼저, 그다음 우대. 같은 그룹 안에서는 공고에 나온 순서(보통 중요한 것부터 적음)."""
    return required_missing + [s for s in preferred_missing if s not in required_missing]


def calc_dday(deadline: date, today: date) -> int:
    """마감까지 남은 날 수. 0이면 오늘 마감, 음수면 지남. (D-3 알림은 Phase 5에서 이 함수로)"""
    return (deadline - today).days
