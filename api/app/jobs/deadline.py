"""마감일 문구 → date. 날짜 계산은 LLM이 아니라 이 순수 함수가 한다."""
import re
from datetime import date, timedelta

# 2026.12.31 / 2026-12-31 / 2026/12/31 / 2026년 12월 31일
_FULL = re.compile(r"(\d{4})\s*[./\-년]\s*(\d{1,2})\s*[./\-월]\s*(\d{1,2})")
# 26.12.20 / '26-12-20 (두 자리 연도)
_YY = re.compile(r"(?<!\d)(\d{2})\s*[./\-]\s*(\d{1,2})\s*[./\-]\s*(\d{1,2})(?!\d)")
_DDAY = re.compile(r"\bD\s*-\s*(\d{1,3})\b", re.I)
_OPEN_END = re.compile(r"채용\s*시|충원|상시|미정")  # "12월 1일 ~ 채용 시": 시작일만 있고 마감일은 없음
# 12/31 / 12.31 / 12월 31일 (연도 없음)
_SHORT = re.compile(r"(\d{1,2})\s*[./월]\s*(\d{1,2})")
# 영어: Dec 15 / December 15, 2026
_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_ENGLISH = re.compile(r"\b(" + "|".join(_MONTHS) + r")[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s*(\d{4}))?", re.I)


def _safe_date(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:  # 2월 30일 같은 잘못된 날짜
        return None


def full_range(raw: str | None, text: str) -> str | None:
    """LLM이 기간의 시작일만 잘라 왔으면("12월 1일" ← "12월 1일 ~ 채용 시") 원문에서 '~' 뒤까지 이어 붙인다."""
    if raw and (m := re.search(re.escape(raw) + r"\s*(?:\([^)\n]*\))?\s*[~～∼][^\n]*", text)):
        return m.group(0).strip()
    return raw


def parse_deadline(raw: str | None, today: date) -> date | None:
    """기간이 적혀 있으면("11.1 ~ 12.31") 마지막 날짜가 마감일.
    연도가 없으면 올해로 보되, 이미 지났으면 내년으로 본다. 상시채용 등은 None."""
    if not raw:
        return None

    start, tilde, end = re.sub("[～∼]", "~", raw).rpartition("~")
    if tilde and start.strip():  # 기간이면 '~' 뒤가 마감일 ("2026.12.01 ~ 12.20"은 앞에만 연도가 있음)
        if d := parse_deadline(end, today):
            return d
        if _OPEN_END.search(end):
            return None

    if full := _FULL.findall(raw):
        return _safe_date(*map(int, full[-1]))

    if yy := _YY.findall(raw):
        y, m, d = map(int, yy[-1])
        return _safe_date(2000 + y, m, d)

    if eng := _ENGLISH.findall(raw):
        mon, d, y = eng[-1]
        m = _MONTHS.index(mon[:3].lower()) + 1
        return _safe_date(int(y), m, int(d)) if y else _no_year(m, int(d), today)

    if short := _SHORT.findall(raw):
        m, d = map(int, short[-1])
        return _no_year(m, d, today)

    if dday := _DDAY.search(raw):  # 붙여넣은 날 기준
        return today + timedelta(days=int(dday.group(1)))
    if re.search(r"오늘|금일", raw):
        return today
    if "내일" in raw:
        return today + timedelta(days=1)
    return None


def _no_year(m: int, d: int, today: date) -> date | None:
    """연도가 없으면 올해로 보되, 이미 지났으면 내년."""
    this_year = _safe_date(today.year, m, d)
    if this_year and this_year < today:
        return _safe_date(today.year + 1, m, d)
    return this_year
