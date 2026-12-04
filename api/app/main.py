"""FastAPI 라우터만 둔다. 로직은 다른 모듈에."""
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from pydantic import BaseModel

from app import config
from app.agent import run as agent
from app.db import store as db
from app.gap.report import stream_report
from app.gap.schema import StatusUpdate
from app.jobs.extract import ExtractionError
from app.jobs.normalize import canonical
from app.jobs.ocr import OcrError, extract_text
from app.jobs.schema import AnalyzeRequest, JobAnalysis
from app.jobs.service import analyze
from app.llm import stream_answer
from app.notify import digest
from app.rag import store


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_schema()  # 테이블이 없으면 생성 (compose healthcheck로 DB 준비 후에 시작됨)
    await agent.init()  # GitHub MCP 도구 불러오기 + LangGraph 그래프 생성
    yield


app = FastAPI(title="GapMap", lifespan=lifespan)

# 웹 화면(Phase 6): 별도 프론트 서버 없이 api가 정적 파일을 같이 내보낸다 → 같은 출처라 CORS 설정 불필요
STATIC = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


async def _ping(url: str) -> str:
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            r = await client.get(url)
        return "ok" if r.status_code == 200 else f"http {r.status_code}"
    except httpx.HTTPError as e:
        return f"down ({type(e).__name__})"


@app.get("/health")
async def health():
    return {
        "api": "ok",
        "ollama": await _ping(f"{config.OLLAMA_BASE_URL}/api/tags"),
        "chroma": await _ping(f"{config.CHROMA_URL}/api/v2/heartbeat"),
        "model": config.OLLAMA_MODEL,
    }


@app.get("/chat")
async def chat(q: str = Query(..., min_length=1)):
    return StreamingResponse(stream_answer(q), media_type="text/plain; charset=utf-8")


# chroma 클라이언트·임베딩 호출은 동기(blocking)라서 async가 아닌 def로 선언 →
# FastAPI가 별도 스레드풀에서 실행해 이벤트 루프(스트리밍 등)를 막지 않는다
@app.post("/resume/ingest")
def resume_ingest():
    return store.ingest()


@app.get("/resume/search")
def resume_search(q: str = Query(..., min_length=1), k: int = Query(3, ge=1, le=10)):
    try:
        return {"query": q, "results": store.search(q, k)}
    except Exception as e:  # 컬렉션이 아직 없을 때 (ingest 전)
        raise HTTPException(404, f"resume 컬렉션이 없습니다. 먼저 POST /resume/ingest 하세요. ({type(e).__name__})")


@app.post("/jobs/analyze", response_model=JobAnalysis)
def jobs_analyze(req: AnalyzeRequest):
    """공고는 사용자가 직접 붙여넣는다 (크롤링 금지)."""
    try:
        return analyze(req.text)
    except ExtractionError as e:
        raise HTTPException(502, str(e))


@app.post("/jobs/ocr")
def jobs_ocr(file: UploadFile = File(...)):
    """복사가 안 되는 공고(이미지·PDF) → 텍스트. 바로 분석하지 않고 사용자가 확인·수정 후 분석한다.
    OCR은 CPU를 쓰는 동기 작업이라 def → 스레드풀에서 실행 (스트리밍 중인 다른 요청을 막지 않음)."""
    try:
        return extract_text(file.filename or "", file.file.read())
    except OcrError as e:
        raise HTTPException(400, str(e))


@app.post("/gap/report")
async def gap_report(req: AnalyzeRequest):
    """공고 → 보유/근거 없음 표 + 점수 + 공부 순서 + AI 공부 가이드 (스트리밍, postgres 저장)."""
    return StreamingResponse(stream_report(req.text), media_type="text/plain; charset=utf-8")


# {name:path} — "CI/CD"처럼 이름에 "/"가 들어간 기술도 받기 위해
@app.patch("/skills/{name:path}")
def skill_set(name: str, body: StatusUpdate):
    """자동 판정이 틀렸을 때 사용자가 직접 상태를 고친다. 다음 리포트부터 반영."""
    canon = canonical(name)
    db.set_override(canon, body.status)
    return {"name": canon, "status": body.status, "source": "user"}


@app.delete("/skills/{name:path}")
def skill_reset(name: str):
    """직접 고친 상태를 지우고 자동 판정으로 되돌린다."""
    canon = canonical(name)
    if not db.delete_override(canon):
        raise HTTPException(404, f"{canon}: 직접 수정한 기록이 없습니다.")
    return {"name": canon, "source": "resume"}


# 통계에서 이상한 항목(OCR 잡음·자격증 등) 숨기기. 지우지 않고 숨김 목록에 넣어서 되돌릴 수 있다
@app.put("/hidden-skills/{name:path}")
def skill_hide(name: str):
    """통계·마감 알림에서 빼고, 다음 분석부터 점수에서도 뺀다 (기존 공고 데이터는 그대로)."""
    db.hide_skill(name.strip())
    return {"name": name.strip(), "hidden": True}


@app.delete("/hidden-skills/{name:path}")
def skill_unhide(name: str):
    if not db.unhide_skill(name.strip()):
        raise HTTPException(404, f"{name}: 숨긴 기록이 없습니다.")
    return {"name": name.strip(), "hidden": False}


class ChatRequest(BaseModel):
    thread_id: str
    message: str


@app.post("/agent/report")
async def agent_report(req: AnalyzeRequest):
    """Phase 3 계산 결과 + ReAct 에이전트가 부족한 정보를 도구로 보충 (스트리밍)."""
    thread_id = agent.new_thread_id()
    return StreamingResponse(
        agent.stream_agent_report(req.text, thread_id),
        media_type="text/plain; charset=utf-8",
        headers={"X-Thread-Id": thread_id},  # 후속 질문용
    )


@app.post("/agent/chat")
async def agent_chat(req: ChatRequest):
    """같은 thread_id로 후속 질문 — 앞의 공고·분석 내용을 기억한다 (LangGraph 메모리)."""
    return StreamingResponse(agent.chat(req.thread_id, req.message), media_type="text/plain; charset=utf-8")


@app.get("/stats")
def stats(limit: int = Query(10, ge=1, le=50)):
    """저장된 공고들에서 자주 요구되는 기술 순위."""
    return db.stats(limit)


# --- n8n이 일정에 맞춰 호출 (Phase 5) ---
@app.get("/alerts/deadlines")
def alerts_deadlines(days: int = Query(3, ge=0, le=30)):
    """마감이 오늘~days일 뒤인 공고 + Discord용 문구. 매일 실행."""
    return digest.deadline_alert(days)


@app.get("/alerts/weekly")
def alerts_weekly():
    """주간 요약 + Discord용 문구. 주 1회 실행."""
    return digest.weekly_summary()
