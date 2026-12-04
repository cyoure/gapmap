"""에이전트 실행 + 스트리밍: 도구 호출 과정(🔧)과 최종 답변 토큰을 흘려보낸다."""
import json
import logging
import re
import uuid
from collections.abc import AsyncIterator

from langchain_core.messages import HumanMessage
from langgraph.errors import GraphRecursionError
from starlette.concurrency import run_in_threadpool

from app.agent.graph import build
from app.agent.mcp import load_github_tools
from app.agent.tools import CONTEXT, LOCAL_TOOLS, dday_text
from app.gap.report import Prepared, prepare
from app.gap.schema import HAVE

log = logging.getLogger("uvicorn.error")

RECURSION_LIMIT = 16  # agent↔tools 왕복 상한 (무한 반복 방지)
# 도구를 부르지 않고 "확인하겠습니다"로 끝내는 답 (작은 모델의 버릇)
_PROMISE = re.compile(r"(확인|검색|조회|호출|찾아보|살펴보)\S*\s*겠습니다|(확인|검색|조회|호출)하겠습니다")
HEADER = "\n## 에이전트 분석\n"
_graph = None


async def init() -> None:
    """서버 시작 시 1회: GitHub MCP 도구를 불러와 그래프를 만든다."""
    global _graph
    tools = LOCAL_TOOLS + await load_github_tools()
    _graph = build(tools)
    log.info("agent ready: tools=%s", [t.name for t in tools])


def _task(p: Prepared, posting: str) -> str:
    """계산이 끝난 결과를 에이전트에게 넘긴다. 공고 원문도 함께 (회사 정보 판단용)."""
    facts = {
        "company": p.a.company,
        "deadline": str(p.a.deadline) if p.a.deadline else None,
        "required": {g.name: g.status for g in p.gaps if g.kind == "required"},
        "preferred": {g.name: g.status for g in p.gaps if g.kind == "preferred"},
        "score": p.score,
        "career": p.career,  # 경력 연차 비교 결과 (함수로 계산됨)
    }
    # 확인할 기술은 함수가 골라서 명시한다 (작은 모델은 '근거 없음'만 골라내는 데 자주 실패)
    to_check = [g.name for g in p.gaps if g.kind == "required" and g.status != HAVE] or ["없음"]
    return f"""다음은 채용공고와, 함수로 계산한 분석 결과입니다.

[분석 결과]
{json.dumps(facts, ensure_ascii=False)}

[공고 원문]
{posting}

할 일 (필요한 도구를 스스로 골라 쓰세요):
1. 공고에 회사 설명이 부족하면 web_search로 회사가 무엇을 하는 곳인지 찾아 2줄로 요약
2. deadline이 있으면 calc_dday로 남은 날짜 확인
3. 근거를 더 찾아볼 기술: {", ".join(to_check)} (이미 '보유'인 기술은 검색하지 않음)
   각 기술 이름으로 search_resume(그리고 있으면 search_my_code)을 호출하고,
   결과에 그 기술이 실제로 나왔을 때만 그 이름을 newly_have에 넣어 calc_match_score로 점수 재계산
4. 마지막에 회사 요약 2줄과 마감 D-day만 씁니다. 보유 기술·점수·공부 순서는 위 리포트에 이미 있으니 쓰지 않습니다."""


async def run(thread_id: str, message: str) -> AsyncIterator[str]:
    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": RECURSION_LIMIT}
    try:
        async for mode, data in _graph.astream(
            {"messages": [HumanMessage(message)]}, config, stream_mode=["updates", "messages"]
        ):
            if mode == "messages":  # LLM 토큰 단위 스트리밍 (최종 답변 글자)
                chunk, meta = data
                if meta.get("langgraph_node") == "agent" and chunk.content:
                    yield chunk.content
            elif "agent" in data:  # 에이전트가 도구를 고른 순간
                for call in data["agent"]["messages"][-1].tool_calls:
                    args = json.dumps(call["args"], ensure_ascii=False)
                    log.info("agent tool call: %s(%s)", call["name"], args[:200])  # 도구·인자만 (결과는 X)
                    yield f"\n🔧 {call['name']}({args})\n"
            elif "tools" in data:  # 도구 실행 결과 (짧게만)
                for m in data["tools"]["messages"]:
                    if m.name == "search_resume":  # 이력서 본문은 화면에 찍지 않는다 (에이전트만 읽음)
                        yield "   ↳ 이력서 문단을 읽음 (개인정보라 내용은 표시 안 함)\n"
                    else:
                        yield f"   ↳ {str(m.content)[:120].replace(chr(10), ' ')}…\n"
    except GraphRecursionError:
        yield f"\n[중단] 도구 호출이 {RECURSION_LIMIT}단계를 넘어 멈췄습니다.\n"
    except Exception as e:
        log.warning("agent failed: %s", type(e).__name__)
        yield f"\n[오류] {type(e).__name__}: {e}\n"


async def stream_agent_report(text: str, thread_id: str) -> AsyncIterator[str]:
    yield "⏳ 공고 분석 중...\n\n"
    p = await prepare(text)
    if isinstance(p, str):
        yield p
        return
    yield p.md + HEADER
    CONTEXT[thread_id] = p  # 점수 도구가 이 공고의 판정 결과를 직접 읽도록
    if len(CONTEXT) > 100:  # 오래된 대화는 버린다 (메모리 보호)
        CONTEXT.pop(next(iter(CONTEXT)))
    answer = ""
    async for piece in run(thread_id, _task(p, text)):
        answer += piece
        yield piece
    job_id = await run_in_threadpool(p.save, p.md + HEADER + answer)
    yield f"\n\n---\n💾 저장됨: job #{job_id} / 후속 질문: POST /agent/chat (thread_id={thread_id})\n"


def _question(p: Prepared, message: str) -> str:
    """후속 질문에 계산 결과를 함께 넘긴다 — 작은 모델은 긴 대화에서 값을 찾지 못하고 지어낸다 (D-16을 '30일 남음'으로)."""
    skills = lambda kind: ", ".join(f"{g.name}({g.status})" for g in p.gaps if g.kind == kind) or "없음"  # noqa: E731
    return f"""[이 공고의 계산 결과 — 함수가 계산한 값이니 그대로 씁니다]
- 매칭 점수: {p.score}점
- 마감: {dday_text(p) or "정보 없음"}
- 필수 기술: {skills("required")}
- 우대 기술: {skills("preferred")}
- 공부 순서: {" → ".join(p.order) or "없음"}

[답변 규칙]
- 아래 질문에만 짧게 답합니다. 앞의 정리 글을 반복하지 않습니다.
- 위 결과로 답할 수 있으면 도구를 부르지 않습니다. 도구 이름이나 "확인하겠습니다"는 쓰지 않습니다.
- '근거 없음'은 아직 공부하지 않은 기술이라는 뜻입니다. 근거를 찾아 달라는 질문일 때만 도구로 찾습니다.
- 공부 질문이면 공부 순서의 앞에서부터, 기술마다 이유 한 줄과 바로 해볼 실습 한 가지를 씁니다.

[질문]
{message}"""


async def chat(thread_id: str, message: str) -> AsyncIterator[str]:
    """후속 질문. 대화 기록은 메모리에만 있어서 서버가 재시작되면 사라진다 → 지어낸 답 대신 안내한다."""
    if thread_id not in CONTEXT:
        yield "⚠️ 앞의 분석 기록이 없어요 (서버가 재시작됐거나 분석이 중단됨). '에이전트 분석'을 다시 실행한 뒤 질문해 주세요.\n"
        return
    answer = ""
    async for piece in run(thread_id, _question(CONTEXT[thread_id], message)):
        answer += piece
        yield piece
    if "🔧" not in answer and _PROMISE.search(answer):  # 말만 하고 끝냈으면 한 번 더 시킨다
        yield "\n\n"
        async for piece in run(thread_id, f"말로만 하지 말고 지금 알맞은 도구를 호출한 뒤, 그 결과로 답하세요. 질문: {message}"):
            yield piece


def new_thread_id() -> str:
    return uuid.uuid4().hex[:12]
