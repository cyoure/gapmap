"""복사가 안 되는 공고(이미지·PDF) → 텍스트. 사용자가 직접 올린 파일만 처리한다 (크롤링 아님).

결과는 바로 분석하지 않고 화면 입력창에 채워서 사용자가 확인·수정하게 한다.
OCR은 오타가 잦아서("Spring" → "Sprlng"), 기술명이 틀리면 갭 분석 전체가 틀어지기 때문.
"""
import io
import re

import numpy as np
import pytesseract
from PIL import Image, ImageOps
from pypdf import PdfReader

from app import config

MAX_BYTES = 10 * 1024 * 1024  # 10MB
MAX_PDF_PAGES = 10
MIN_WIDTH = 2400  # 이보다 작은 이미지는 키워서 인식 — Tesseract는 글자가 작으면 한글을 많이 틀림 (1600·2400·3000 비교 결과)
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}


class OcrError(ValueError):
    pass


# --- 표 나누기 ---
# 표로 된 공고를 통째로 읽으면 Tesseract가 가로줄 단위로 읽어 옆 칸 글자가 한 줄에 섞인다
# ("서버 보안패치 ... ㆍ서버관리 경력 5년 이상"). 표 선을 찾아 칸마다 따로 읽으면 섞이지 않는다.
# 표 선은 연회색이라 이진화(160)하면 지워지므로, 이진화 전 회색조 "원본 크기"에서 찾는다.
# (먼저 키우면 선이 번져서, 잘라낸 칸 가장자리에 남은 흐린 선이 글자로 읽힘: PHP → "마10")
BG_DIFF = 8       # 배경색(가장 흔한 밝기)과 이만큼 다르면 배경이 아님 → 흰 배경의 연회색 선, 회색 머리글 안의 선 모두 잡힘
LINE_RATIO = 0.8  # 한 줄의 80% 이상이 배경이 아니면 표 선
LINE_MAX = 6      # 이보다 두꺼운 덩어리는 선이 아니라 색칠된 행·열(회색 머리글) → 따로 한 칸으로
MIN_CELL = 15     # 이보다 좁은 틈은 칸으로 치지 않음 (원본 픽셀)
EDGE = 2          # 칸을 자를 때 선 옆을 조금 더 깎음 (선 잔상 방지)
PAD = 30          # 잘라낸 칸 둘레에 배경색 여백 — Tesseract는 글자가 가장자리에 붙으면 인식이 흔들림
HEADER_MAX = 20   # 첫 줄 칸들이 이보다 짧은 한 줄짜리면 머리글로 보고 아래 칸에 붙인다


def _read(img: Image.Image, psm: int) -> str:
    """psm 4: 크기가 다른 글줄이 이어진 한 단(공고 전체) / psm 6: 고른 글자 덩어리 하나(표의 한 칸).
    흑백 이진화 — 연한 색 배경·회색 글씨 공고에서 글자 경계가 또렷해짐 (표 칸에서도 배율 16개 중 12개 정확 vs 안 하면 10개)."""
    img = ImageOps.autocontrast(img).point(lambda p: 255 if p > 160 else 0)
    return pytesseract.image_to_string(img, lang=config.OCR_LANG, config=f"--psm {psm}").strip()


def _not_bg(px: np.ndarray) -> np.ndarray:
    """배경(가장 흔한 밝기)과 다른 픽셀 = True."""
    bg = np.bincount(px.ravel()).argmax()
    return np.abs(px.astype(int) - int(bg)) > BG_DIFF


def _spans(mask: np.ndarray, axis: int) -> list[tuple[int, int]]:
    """선과 선 사이 구간 = 칸. axis=1이면 가로선으로 행을, axis=0이면 세로선으로 열을 나눈다.
    두꺼운 덩어리(색칠된 머리글 행)는 경계로만 쓰고 그 자체를 한 칸으로 둔다."""
    groups: list[list[int]] = []
    for i in np.flatnonzero(mask.mean(axis=axis) >= LINE_RATIO):
        if groups and i - groups[-1][1] <= 1:
            groups[-1][1] = i
        else:
            groups.append([i, i])
    spans, start = [], 0
    for a, b in groups:
        if a - start >= MIN_CELL:
            spans.append((start, a))
        if b - a >= LINE_MAX:  # 선이 아니라 색칠된 칸
            spans.append((a, b + 1))
        start = b + 1
    if mask.shape[1 - axis] - start >= MIN_CELL:
        spans.append((start, mask.shape[1 - axis]))
    return spans


def _table_cells(gray: Image.Image) -> list[list[Image.Image]] | None:
    """가로선으로 행을, 행마다 (그 행의 배경색 기준으로) 세로선으로 칸을 나눈다. 세로선이 없으면 표가 아님 → None."""
    px = np.asarray(gray)
    rows = []
    for y0, y1 in _spans(_not_bg(px), 1):
        band = _not_bg(px[y0:y1])
        cells = []
        for x0, x1 in _spans(band, 0):
            if not band[:, x0:x1].any():  # 빈 칸
                continue
            box = (x0 + EDGE * (x0 > 0), y0 + EDGE * (y0 > 0), x1 - EDGE * (x1 < gray.width), y1 - EDGE * (y1 < gray.height))
            cells.append(gray.crop(box))
        rows.append(cells)
    return rows if any(len(r) > 1 for r in rows) else None


def _scaled(img: Image.Image, scale: float) -> Image.Image:
    return img if scale <= 1 else img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)


def _padded(cell: Image.Image) -> Image.Image:
    bg = int(np.bincount(np.asarray(cell).ravel()).argmax())
    return ImageOps.expand(cell, PAD, fill=bg)


def _trim(texts: list[str]) -> list[str]:
    """줄 양 끝의 빈 칸 제거: 캡처에 찍힌 표 바깥 여백이 머리글 줄에서만 칸으로 잡혀 본문과 칸 수가 어긋난다."""
    while texts and not texts[0]:
        texts = texts[1:]
    while texts and not texts[-1]:
        texts = texts[:-1]
    return texts


def _ocr_table(rows: list[list[Image.Image]], scale: float) -> str:
    texts = [t for row in rows if (t := _trim([_read(_scaled(_padded(cell), scale), 6) for cell in row]))]
    # 머리글 후보 = 칸이 여러 개인 첫 줄 (그 위는 표 바깥의 제목 글)
    top = next((i for i, row in enumerate(texts) if len(row) > 1), 0)
    head = texts[top] if texts else []
    # 첫 줄이 "담당업무 | 자격요건 | 우대사항" 같은 머리글이면 아래 칸마다 붙인다 → LLM이 필수/우대를 구분
    use_head = len(texts) > top + 1 and all(len(h) <= HEADER_MAX and "\n" not in h for h in head)
    out = []
    for r, row in enumerate(texts):
        for c, t in enumerate(row):
            if not t:
                continue
            if use_head and r > top and len(row) == len(head) and head[c]:
                t = f"[{head[c]}]\n{t}"
            out.append(t)
    return "\n\n".join(out)


def _ocr_image(img: Image.Image) -> str:
    img = ImageOps.exif_transpose(img).convert("L")  # 회색조
    scale = MIN_WIDTH / img.width  # 작은 이미지는 폭 2400 기준으로 키움 (표면 칸마다 같은 배율)
    rows = _table_cells(img)  # 표 선은 원본 크기에서 찾는다
    return _ocr_table(rows, scale) if rows else _read(_scaled(img, scale), 4)


def _clean(text: str) -> str:
    lines = [ln.strip() for ln in text.replace("\x00", " ").splitlines()]  # PDF 추출의 NUL 구분자 (DB에 못 넣음)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _from_pdf(data: bytes) -> tuple[str, str]:
    """글자가 들어 있는 PDF는 그대로 추출, 스캔본(이미지만 있음)이면 페이지 이미지를 OCR."""
    pages = PdfReader(io.BytesIO(data)).pages[:MAX_PDF_PAGES]
    text = "\n\n".join(p.extract_text() or "" for p in pages)
    if len(text.strip()) >= 50:
        return text, "pdf-text"
    images = [im.image for p in pages for im in p.images]
    if not images:
        raise OcrError("PDF에서 글자도 이미지도 찾지 못했습니다.")
    return "\n\n".join(_ocr_image(im) for im in images), "ocr"


def extract_text(filename: str, data: bytes) -> dict:
    if len(data) > MAX_BYTES:
        raise OcrError(f"파일이 너무 큽니다 (최대 {MAX_BYTES // 1024 // 1024}MB).")
    ext = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ""
    if ext == ".pdf":
        text, method = _from_pdf(data)
    elif ext in IMAGE_TYPES or not ext:  # 클립보드에서 붙여넣은 캡처는 이름이 image.png
        try:
            img = Image.open(io.BytesIO(data))
        except Exception:
            raise OcrError("이미지 파일을 열 수 없습니다.")
        text, method = _ocr_image(img), "ocr"
    else:
        raise OcrError(f"지원하지 않는 형식입니다: {ext} (이미지 또는 PDF)")
    text = _clean(text)
    if not text:
        raise OcrError("글자를 찾지 못했습니다. 더 크게 캡처해 보세요.")
    return {"text": text, "method": method, "chars": len(text)}
