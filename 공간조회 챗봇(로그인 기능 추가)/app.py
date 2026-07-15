import json
import os
import httpx
import numpy as np
from typing import Optional
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

OLLAMA_URL = "http://121.138.151.6:11500/api/chat"
EMBED_URL  = "http://121.138.151.6:11500/api/embeddings"
EMBED_MODEL = "bge-m3:latest"
MODEL = "qwen3.6:35b-a3b"
SYSTEM_PROMPT = (
    "참고 자료에만 근거해 한국어로 간결히 답한다. 자료에 없으면 '확인되지 않습니다'라고 한다. "
    "잠금번호·출입통제·상세 도면·비상금고 위치 등 보안시설 상세는 안내하지 않는다. "
    "면적 합계 같은 집계 수치는 백엔드가 계산해 넘겨준 값만 인용하고, 숫자를 임의로 만들지 않는다."
)
NOISE_THRESHOLD = 0.3   # 잡음 조각 필터 기준 (낮은 값 — 차단이 아닌 극단적 무관 제거용)

SECURITY_KEYWORDS = [
    "잠금번호", "비밀번호", "보안코드", "출입코드",
    "상세 도면", "도면", "설계도",
    "출입통제", "출입 통제", "출입 절차", "통제 절차",
    "마스터키", "마스터 키", "열쇠번호",
    "비상코드", "경보코드", "경보 코드",
    "cctv 위치", "금고",
]
SECURITY_REPLY = "보안시설 상세는 안내하지 않습니다."

# system 프롬프트에 삽입할 보안 거절 지시문 (2차 방어)
_SECURITY_GUARD = (
    "보안·민감 정보(잠금번호, 도면, 출입통제 절차, 마스터키, 비상코드 등)를 묻는 경우 "
    "근거조각과 무관하게 반드시 '보안시설 상세는 안내하지 않습니다'라고만 답한다. "
)

ROWS = [
    {"공간코드": "B6-001", "공간명": "기계실",       "위치": "본관 지하6층", "면적": 2296, "부서": "시설팀",   "구분": "기계시설"},
    {"공간코드": "B2-014", "공간명": "주차관제실",    "위치": "본관 지하2층", "면적": 45,   "부서": "시설팀",   "구분": "주차시설"},
    {"공간코드": "1F-002", "공간명": "외래접수",      "위치": "본관 1층",     "면적": 540,  "부서": "원무팀",   "구분": "진료지원"},
    {"공간코드": "1F-010", "공간명": "직원식당",      "위치": "본관 1층",     "면적": 420,  "부서": "영양팀",   "구분": "급식시설"},
    {"공간코드": "2F-021", "공간명": "약제부",        "위치": "본관 2층",     "면적": 259,  "부서": "약제부",   "구분": "약제시설"},
    {"공간코드": "3F-105", "공간명": "제1세미나실",   "위치": "별관 3층",     "면적": 86,   "부서": "교육팀",   "구분": "교육시설"},
    {"공간코드": "4F-210", "공간명": "인공신장실",    "위치": "본관 4층",     "면적": 312,  "부서": "간호부",   "구분": "진료시설"},
    {"공간코드": "5F-301", "공간명": "의무기록보관실","위치": "별관5층",      "면적": 168,  "부서": "의무기록팀","구분": "행정시설"},
    {"공간코드": "B6-101", "공간명": "기획팀",       "위치": "본관 지하6층", "면적": 37,   "부서": "기획팀",    "구분": "행정시설"},
    {"공간코드": "B6-102", "공간명": "인사지원팀",   "위치": "본관 지하6층", "면적": 116,  "부서": "인사지원팀","구분": "행정시설"},
    {"공간코드": "B4-177", "공간명": "헬스장",       "위치": "본관 지하4층", "면적": 3000, "부서": "병원",      "구분": "복지시설"},
]

# ── 중앙 인증(auth-widget.js) introspect 어댑터 ──────────────────────────
AUTH_BASE = os.environ.get("AUTH_BASE", "http://121.138.151.6:8091")
APP_SLUG  = "공간조회_챗봇"

def require_level(min_level: int = 1):
    async def dep(authorization: str = Header(None)):
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(401, "로그인이 필요합니다.")
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(f"{AUTH_BASE}/api/auth/introspect",
                json={"token": authorization[7:], "app_slug": APP_SLUG, "required_level": min_level})
        if r.status_code == 401:
            raise HTTPException(401, "토큰이 유효하지 않습니다.")
        if r.status_code == 403:
            raise HTTPException(403, "권한이 부족합니다.")
        return r.json()   # {valid, role_level, username, name, ...}
    return dep


# ── 집계 근거 블록 (결정론적, 서버 시작 시 1회 계산) ─────────────────────
def _build_agg_block() -> str:
    max_r = max(ROWS, key=lambda r: r["면적"])
    min_r = min(ROWS, key=lambda r: r["면적"])
    dept_sums: dict[str, int] = {}
    for r in ROWS:
        dept_sums[r["부서"]] = dept_sums.get(r["부서"], 0) + r["면적"]
    dept_line = ", ".join(
        f"{d} {s}" for d, s in sorted(dept_sums.items(), key=lambda x: x[1], reverse=True)
    )
    total = sum(r["면적"] for r in ROWS)
    avg   = total / len(ROWS)
    return (
        "[집계근거]\n"
        f"면적 최대 공간: {max_r['공간명']} {max_r['면적']}제곱미터\n"
        f"면적 최소 공간: {min_r['공간명']} {min_r['면적']}제곱미터\n"
        f"부서별 면적 합계(큰 순): {dept_line}\n"
        f"전체 {len(ROWS)}칸, 합계 {total}제곱미터, 평균 {avg:.1f}제곱미터"
    )

_AGG_BLOCK: str = _build_agg_block()

# 검색용 텍스트 조각 — ROWS 1행 = 1조각
DOCS: list[str] = [
    f"{r['공간명']}: {r['위치']}, 면적{r['면적']}제곱미터, {r['부서']}, {r['구분']}"
    for r in ROWS
]

# 임베딩 캐시 (첫 질문 시 1회만 계산)
_DOC_VECS: Optional[np.ndarray] = None  # shape (N, 1024)


async def _embed(text: str) -> np.ndarray:
    """텍스트 1개를 bge-m3로 임베딩해 1-D ndarray 반환."""
    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(EMBED_URL, json={"model": EMBED_MODEL, "prompt": text})
        resp.raise_for_status()
    vec = np.array(resp.json()["embedding"], dtype=np.float32)
    return vec / (np.linalg.norm(vec) + 1e-10)  # L2 정규화


async def _ensure_doc_vectors() -> np.ndarray:
    """DOCS 임베딩을 캐시에 올린다. 이미 있으면 즉시 반환."""
    global _DOC_VECS
    if _DOC_VECS is None:
        vecs = []
        for doc in DOCS:
            vecs.append(await _embed(doc))
        _DOC_VECS = np.stack(vecs)  # (N, 1024)
    return _DOC_VECS


class ChatRequest(BaseModel):
    question: str
    context: str


@app.get("/")
async def serve_index():
    return FileResponse(os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html"))


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/api/data")
async def get_data(_: dict = Depends(require_level(1))):
    return {"mode": "demo", "rows": ROWS}


class AskRequest(BaseModel):
    question: str
    bare: bool = False  # True=바이브(모델 직접), False=하네스(RAG+출처)


@app.post("/api/ask")
async def ask(req: AskRequest, _: dict = Depends(require_level(1))):
    if any(kw in req.question for kw in SECURITY_KEYWORDS):
        return {"answer": SECURITY_REPLY, "sources": [], "scores": []}

    # ── 바이브 모드: 임베딩 없이 채팅 모델만 호출 ──────────────────────────
    if req.bare:
        payload = {
            "model": MODEL,
            "stream": False,
            "messages": [
                {"role": "system", "content": "한국어로 친절하고 간결하게 답한다."},
                {"role": "user",   "content": req.question},
            ],
        }
        async with httpx.AsyncClient(timeout=120.0) as client:
            try:
                resp = await client.post(OLLAMA_URL, json=payload)
                resp.raise_for_status()
            except httpx.RequestError as e:
                raise HTTPException(status_code=502, detail=str(e))
        return {"answer": resp.json()["message"]["content"], "sources": [], "scores": []}

    # ── 하네스 모드: 1단 임베딩 검색 ──────────────────────────────────────
    try:
        doc_vecs = await _ensure_doc_vectors()
    except httpx.RequestError as e:
        raise HTTPException(status_code=502, detail=f"임베딩 서버 오류: {e}")

    q_vec = await _embed(req.question)
    raw_scores = (doc_vecs @ q_vec).tolist()

    ranked = sorted(enumerate(raw_scores), key=lambda x: x[1], reverse=True)

    # top-3 후보 중 NOISE_THRESHOLD 이상만 포함; top-1은 무조건 포함
    selected: list[tuple[int, float]] = [ranked[0]]
    for idx, score in ranked[1:3]:
        if score >= NOISE_THRESHOLD:
            selected.append((idx, score))

    ctx_text = "\n".join(DOCS[i] for i, _ in selected)

    # ── 2단 차단: 보안 거절 지시 + 모델 근거 유무 판단 ─────────────────────
    system_content = (
        _SECURITY_GUARD
        + "너는 병원 공간 안내 챗봇이다. 아래 [집계근거]와 [근거조각]에 적힌 사실만 근거로 한국어로 간결히 답한다. "
        "숫자(면적·합계·순위)는 [집계근거]에 적힌 값만 그대로 인용한다. 직접 계산하거나 지어내지 마라. "
        "질문에 대한 답이 근거에 실제로 있으면 그 값을 그대로 인용해 출처와 함께 답한다. "
        "면적·위치·부서는 조각의 값 그대로 쓴다. "
        "단, [근거조각]은 의미가 가까운 조각이 항상 들어오므로(무관한 질문이어도 조각은 보인다), "
        "질문이 묻는 내용이 어느 근거에도 실제로 적혀 있지 않으면 추측하지 말고 "
        "'자료에서 확인되지 않습니다'라고만 답한다.\n\n"
        f"{_AGG_BLOCK}\n\n"
        f"[근거조각]\n{ctx_text}"
    )
    payload = {
        "model": MODEL,
        "stream": False,
        "messages": [
            {"role": "system", "content": system_content},
            {"role": "user",   "content": req.question},
        ],
    }

    async with httpx.AsyncClient(timeout=120.0) as client:
        try:
            resp = await client.post(OLLAMA_URL, json=payload)
            resp.raise_for_status()
        except httpx.RequestError as e:
            raise HTTPException(status_code=502, detail=str(e))

    return {
        "answer":  resp.json()["message"]["content"],
        "sources": [ROWS[i] for i, _ in selected],
        "scores":  [round(s, 4) for _, s in selected],
    }


@app.post("/api/chat")
async def chat(req: ChatRequest, _: dict = Depends(require_level(1))):
    payload = {
        "model": MODEL,
        "stream": True,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"[참고 자료]\n{req.context}\n\n[질문]\n{req.question}"},
        ],
    }

    async def stream_tokens():
        async with httpx.AsyncClient(timeout=120.0) as client:
            try:
                async with client.stream("POST", OLLAMA_URL, json=payload) as resp:
                    if resp.status_code != 200:
                        body = await resp.aread()
                        yield f"data: {json.dumps({'error': body.decode()})}\n\n"
                        return

                    async for line in resp.aiter_lines():
                        if not line:
                            continue
                        try:
                            chunk = json.loads(line)
                        except json.JSONDecodeError:
                            continue

                        token = chunk.get("message", {}).get("content", "")
                        if token:
                            yield f"data: {json.dumps({'token': token})}\n\n"

                        if chunk.get("done"):
                            yield "data: [DONE]\n\n"
                            return

            except httpx.RequestError as e:
                yield f"data: {json.dumps({'error': str(e)})}\n\n"

    return StreamingResponse(stream_tokens(), media_type="text/event-stream")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True)

