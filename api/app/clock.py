"""한국 날짜. 컨테이너 시계는 UTC라서 마감일·D-day·경력 계산은 모두 이 함수의 '오늘'을 기준으로 한다."""
from datetime import date, datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))


def today_kst() -> date:
    return datetime.now(KST).date()
