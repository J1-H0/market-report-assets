#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
마감 리포트 렌더러(단일 파일) — slots.json -> body.html / body.txt

  python3 mkreport.py slots.json [outdir]

종료 코드
  0 = GATE PASS      (초안을 만들어도 된다)
  3 = GATE HOLD      (본문에 사실관계 위반이 있다. 고쳐서 다시 렌더할 것)
  2 = 사용법 오류

설계 원칙
  - LLM은 값만 만든다. 색·막대폭·[미확보]·부호 표기·게이트는 전부 여기서 결정한다.
  - null = 미확보. 절대 근사치로 대체하지 않는다.
  - 표준 라이브러리만 사용(클라우드 런타임에 numpy/pandas 없음).

메일 HTML 제약(2026-09-22 실측, Gmail 초안 저장 시점에 적용됨)
  - CSS `background` 단축 속성은 통째로 삭제된다. `background-color`와 bgcolor 속성은 남는다.
  - <!doctype>/<html>/<head>/<body>/role 속성은 삭제된다. 페이지 배경을 body에 걸면 사라진다.
  - 웹폰트는 로드되지 않는다. monospace 지정은 타자기체 폴백으로 보인다.
  => 배경이 필요한 곳은 전부 bgcolor 속성 + background-color 두 벌로 선언한다.
"""

import sys, os, json, re, html
from datetime import date, datetime, timedelta

# ── 내용 품질 게이트 단계 (2026-12-23 B안) ────────────────────────────────
#   "warn"  = [내용] 검사는 전부 WARN만 낸다(메일을 막지 않는다). 도입 첫 1~2주.
#   "block" = 같은 검사 중 '승격 대상'이 BLOCK이 된다(종료 코드 3).
#             '원인 미확인'·'결과 미확인'이라고 적은 칸은 block 단계에서도 통과한다.
#             글자 맞춤으로 추정하는 검사(본문 속 종목·일정 누락·핵심어 이탈·인계)는 계속 WARN.
CONTENT_GATE = "warn"

# ── 팔레트 (지시서 §1-3 확정) ─────────────────────────────────────────────
UP, DOWN, FLAT, NA = "#C8102E", "#1D5BB0", "#1E8449", "#8a877f"
INK, MUTED = "#1a1a1a", "#6b6963"
FLAT_EPS = 0.05           # ±0.05% 이내 = 보합
BAR_MAX_PX = 118          # 템플릿 막대 칸 폭

BANDS = {
    "us": {"BAND": "#0B2A4A", "BAND_TINT": "#eef2f6", "MARKET_TAG": "US MARKET"},
    "kr": {"BAND": "#0F3D3E", "BAND_TINT": "#eaf1f1", "MARKET_TAG": "KR MARKET"},
}

DIR_COLORS = {"긍정": UP, "부담": DOWN, "주의": MUTED, "중립": MUTED}

MISSING = "[미확보]"
# 확정 슬롯에 들어가면 안 되는 말 (지시서 §4-E-4)
HEDGE_WORDS = ["약 ", "추정", "근사", "가량", "안팎", "내외"]
WEEKDAY_KO = "월화수목금토일"

# ── 금지어 — 본문 어디에도 쓰지 않는다 ───────────────────────────────────
#   '시금석'은 2026-09-23 사용자 지시로 폐기. 같은 자리는 '트리거'다.
BANNED_WORDS = ["시금석"]

# 공부섹터 3행 기본 라벨 (근거 / 트리거 / 포인트)
DEEP_ROW_LABELS = ["근거", "트리거", "포인트"]
# 옛 라벨 -> 새 라벨 (slots가 옛말을 보내와도 렌더 단계에서 갈아끼운다)
DEEP_ROW_RENAME = {"시금석": "트리거"}

# ── B-1: 미확보 슬롯의 대상은 본문 판단 문장에 쓸 수 없다 ────────────────
#   (슬롯 라벨에 들어 있는 말, 본문에서 금지되는 말)
NULL_TOPIC_WORDS = [
    (("WTI", "유가", "원유"),        ("유가", "원유", "WTI", "브렌트", "oil", "Oil", "OIL")),
    (("GLD",),                      ("GLD", "금값", "금 가격", "귀금속")),
    (("TLT",),                      ("TLT", "장기국채")),
    (("VIX",),                      ("VIX", "변동성지수")),
    (("공포탐욕", "F&G", "FEAR", "Fear"),
                                    ("공포탐욕", "공포·탐욕", "공포 탐욕", "탐욕지수", "Fear&Greed")),
    (("10년물",),                   ("10년물", "장기금리")),
    (("2년물",),                    ("2년물", "단기금리")),
    (("2s10s", "2S10S"),            ("2s10s", "장단기 스프레드", "스프레드")),
    (("원/달러", "USDKRW"),          ("원/달러", "환율")),
    (("러셀",),                     ("러셀",)),
    (("SOX", "필라델피아 반도체"),    ("SOX", "필라델피아 반도체")),
    (("SMH",),                      ("SMH",)),
    (("EWY",),                      ("EWY",)),
    (("TSM", "TSMC"),               ("TSMC",)),
    (("쿠팡", "CPNG"),               ("쿠팡",)),
    # ── 국내장 ──
    (("코스피", "KOSPI"),            ("코스피", "KOSPI")),
    (("코스닥", "KOSDAQ"),           ("코스닥", "KOSDAQ")),
    (("거래대금",),                  ("거래대금",)),
    (("외국인",),                    ("외국인", "외인")),
    (("기관",),                      ("기관",)),
    (("개인",),                      ("개인",)),
]

# ── B-3: 내부 사정 문자열 (푸터 한 줄과 제목 꼬리표 외에는 금지) ─────────
INTERNAL_WORDS = ["시트A", "시트B", "시트C", "시트 A", "시트 B", "시트 C",
                  "노션", "프록시", "stale", "Stale", "STALE", "백필",
                  "EDGAR", "slots.json", "게이트", "롤링 OLS", "미산출",
                  # 국내장 — 파이프라인 사정
                  "KIS", "Raw Data", "미반영", "폴백", "네이버 폴백", "PDF"]

# ── B-2: 발표 요일이 고정된 지표 (요일이 어긋나면 그 행은 틀린 것) ───────
FIXED_WEEKDAY = [
    (("신규 실업수당", "실업수당 청구", "실업보험 청구"), "목"),
    (("원유재고", "원유 재고", "EIA"),                    "수"),
    (("천연가스 재고", "천연가스재고"),                     "목"),
    (("옵션만기", "옵션 만기", "동시만기", "선물옵션 만기"), "목"),   # 한국 파생 만기일
]

# ── B-4: 최상급·기록 표현 ────────────────────────────────────────────────
SUPERLATIVE_PATS = ["사상 첫", "사상 최고", "사상 최저", "역대", "최대 상승", "최대 하락",
                    "최고치", "최저치", "신기록", "최강", "처음으로", "최초", "돌파",
                    "번째 기업", "번째로", r"\d+년 만"]
# 근거가 이 말들로만 되어 있으면 '확인'이 아니다 (기사 제목·전망은 근거가 아니다)
WEAK_BASIS_RE = re.compile(r"기사|헤드라인|제목|보도|전망|임박|관측|예상|set to|expected|likely")


# ── 작은 템플릿 엔진 ──────────────────────────────────────────────────────
# {{#NAME}}…{{/NAME}}  : NAME이 리스트면 반복, 불리언이면 조건
# {{KEY}}              : 치환 (HTML 이스케이프, RAW_ 접두는 원문 유지)
SECTION_RE = re.compile(r"\{\{#([A-Z0-9_]+)\}\}(.*?)\{\{/\1\}\}", re.S)
VAR_RE = re.compile(r"\{\{([A-Z0-9_]+)\}\}")


# ── 긴 본문 문단 나누기 (2026-12-24 문단판) ───────────────────────────────
#   문장·숫자는 그대로 두고 보이는 문단만 나눈다. 게이트·장부는 원문(slots)을 그대로 읽는다.
#   - 본문에 줄바꿈이 있으면 그 줄바꿈을 문단 경계로 쓴다(문장 나누기는 하지 않는다).
#   - 없으면 '…다.' 뒤 공백에서 문장을 나누고, 문장 하나를 한 문단으로 둔다.
#     단, PARA_MIN 글자보다 짧은 문장이 이어지면 한 문단으로 묶는다.
PARA_MIN = 90
PARA_GAP = "10px"                           # 문단 사이 간격(마지막 문단은 원래 여백)
SENT_SPLIT_RE = re.compile(r"(?<=다\.)\s+(?=\S)")


def paragraphs(text):
    t = (text or "").strip()
    if not t:
        return []
    if "\n" in t:
        return [re.sub(r"\s+", " ", x).strip() for x in re.split(r"\n+", t) if x.strip()]
    out = []
    for x in (y.strip() for y in SENT_SPLIT_RE.split(t)):
        if not x:
            continue
        if out and len(out[-1]) < PARA_MIN and len(x) < PARA_MIN:
            out[-1] += " " + x
        else:
            out.append(x)
    return out


def para_html(text, style, last_margin):
    ps = paragraphs(text) or [""]
    n = len(ps)
    return "".join('<p style="margin:0 0 {} 0; {}">{}</p>'.format(
        last_margin if i == n - 1 else PARA_GAP, style, html.escape(p, quote=True))
        for i, p in enumerate(ps))


def plain_paras(text):
    return "\n\n".join(paragraphs(text))


def render(tpl, ctx):
    def section(m):
        name, inner = m.group(1), m.group(2)
        val = ctx.get(name)
        if isinstance(val, list):
            return "".join(render(inner, {**ctx, **item}) for item in val)
        return render(inner, ctx) if val else ""

    prev = None
    while prev != tpl:                      # 중첩 섹션을 안쪽부터 펼친다
        prev = tpl
        tpl = SECTION_RE.sub(section, tpl)

    def var(m):
        v = ctx.get(m.group(1))
        if v is None:
            return ""
        return v if m.group(1).startswith("RAW_") else html.escape(str(v), quote=True)

    return VAR_RE.sub(var, tpl)


# ── 값 → 표시 변환 ────────────────────────────────────────────────────────
def color_of(chg):
    if chg is None:
        return NA
    if abs(chg) <= FLAT_EPS:
        return FLAT
    return UP if chg > 0 else DOWN


def fmt_chg(chg, unit="%", digits=2):
    """등락 표기. bp는 부호 붙인 소수 1자리, %는 소수 2자리."""
    if chg is None:
        return MISSING
    if unit == "bp":
        return "{:+.1f}bp".format(chg)
    return "{:+.{d}f}{u}".format(chg, d=digits, u=unit)


def is_blank(t):
    """값이 비어 있는 슬롯인가. null(수집 실패)과 ""(의도적 빈칸, 휴장) 둘 다."""
    v = t.get("value")
    return v is None or str(v).strip() == ""


def cell(value, chg=None, unit="%", digits=2, sub=None, tone=None):
    """타일 한 칸: VALUE / VALUE_COLOR / CHG / COLOR 를 만든다.

    값이 없으면 아랫줄은 빈 문자열이다 — [미확보]를 한 칸에 두 번 찍지 않는다(A-3).

    value=None  -> [미확보](회색)          value=""   -> 빈칸 (휴장 등 '해당 없음')
    sub="문구"  -> 아랫줄에 등락 대신 그 문구 (억원 순매수 / 공포 …)
    tone="flat" -> 부호가 없는 지표(Fear&Greed). 색을 회색으로 고정한다.
    digits=n    -> % 소수 자릿수 (WTI는 1자리)
    """
    missing = value is None
    blank = is_blank({"value": value})
    if blank:
        chg_text = ""
    elif sub is not None:
        chg_text = str(sub)
    else:
        chg_text = fmt_chg(chg, unit, digits)
    return {
        "VALUE": MISSING if missing else str(value),
        "VALUE_COLOR": NA if missing else INK,
        "CHG": chg_text,
        "COLOR": NA if blank else (MUTED if tone == "flat" else color_of(chg)),
    }


def tile(t):
    d = cell(t.get("value"), t.get("chg"), t.get("unit", "%"),
             digits=t.get("digits", 2), sub=t.get("sub"), tone=t.get("tone"))
    d["LABEL"] = t.get("label", "")
    if t.get("note"):
        d["LABEL"] = "{} · {}".format(d["LABEL"], t["note"])
    return d


def tiles_of(items, per_row=None):
    """타일 목록 -> 컨텍스트. 칸 폭 W를 개수에 맞춰 나눈다."""
    out = [tile(t) for t in (items or [])]
    n = per_row or len(out) or 1
    for d in out:
        d["W"] = int(100 // n)
    return out


def sector_unit(item, market="us"):
    """섹터 등락 단위. 국내장은 상대강도라 %p, 미국장은 등락률이라 %. 항목에 unit이 있으면 그것을 쓴다."""
    return item.get("unit") or ("%p" if market == "kr" else "%")


def bars(items, market="us", top=None):
    """섹터 중앙축 막대. 폭 = max(1, |chg| / max|chg| * 118)px. top을 주면 그 눈금을 쓴다."""
    if top is None:
        vals = [abs(s["chg"]) for s in items if s.get("chg") is not None]
        top = max(vals) if vals else 0.0
    out = []
    for s in items:
        chg = s.get("chg")
        px = 0 if (chg is None or top == 0) else max(1, int(round(abs(chg) / top * BAR_MAX_PX)))
        out.append({
            "NAME": s.get("name", ""),
            "CHG": fmt_chg(chg, sector_unit(s, market)),
            "RAW": "({})".format(fmt_chg(s["raw"], "%")) if s.get("raw") is not None else "",
            "COLOR": color_of(chg),
            "BAR_PX": px,
            "PAD_PX": max(0, BAR_MAX_PX - px),
            "IF_PAD": bool(BAR_MAX_PX - px > 0),
            "IF_POS": bool(chg is not None and chg > FLAT_EPS),
            "IF_NEG": bool(chg is not None and chg < -FLAT_EPS),
        })
    return out


def table(spec):
    """{"head":[["종목","left"],…], "rows":[[셀,…],…]} -> 헤더/행 컨텍스트.

    셀은 문자열이거나 {"t":텍스트,"chg":수치} — 후자면 부호에 따라 색이 붙는다.
    """
    aligns = [a for _, a in spec.get("head", [])]
    head = [{"TEXT": t, "ALIGN": a} for t, a in spec.get("head", [])]
    rows = []
    for r in spec.get("rows", []):
        cells = []
        for i, c in enumerate(r):
            align = aligns[i] if i < len(aligns) else "left"
            if isinstance(c, dict):
                txt = c.get("t")
                if txt is None and c.get("chg") is not None:
                    txt = fmt_chg(c["chg"], c.get("unit", "%"))
                cells.append({
                    "TEXT": MISSING if txt is None else str(txt),
                    "ALIGN": align,
                    "COLOR": NA if txt is None else color_of(c.get("chg")) if "chg" in c else INK,
                })
            else:
                cells.append({"TEXT": str(c), "ALIGN": align, "COLOR": INK})
        rows.append({"CELLS": cells})
    return head, rows


# ── 슬롯 정합 (A-3) ───────────────────────────────────────────────────────
def _find(items, *needles):
    for it in items or []:
        lab = str(it.get("label", ""))
        if any(n in lab for n in needles):
            return it
    return None


def sync_us10y(s):
    """미국 10년물은 슬롯 하나다. 상단 타일과 섹션 3 금리 타일이 달라질 수 없다(A-3).

    정본은 상단 타일(시트A). 상단이 비어 있고 금리 타일에만 값이 있으면 반대로 채운다.
    """
    a = _find(s.get("tiles"), "10년물")
    b = _find(s.get("rate_tiles"), "10년물")
    if not a or not b:
        return None
    src, dst = (a, b) if a.get("value") is not None else (b, a)
    note = None
    if (dst.get("value"), dst.get("chg")) != (src.get("value"), src.get("chg")):
        note = "10년물 슬롯 정합: {} {} -> {} {} (정본 {})".format(
            dst.get("value"), dst.get("chg"), src.get("value"), src.get("chg"),
            "상단 타일" if src is a else "금리 타일")
    dst["value"], dst["chg"] = src.get("value"), src.get("chg")
    dst["unit"] = src.get("unit", dst.get("unit", "bp"))
    return note


def drop_upside_less_rows(s):
    """현재가가 없으면 Upside를 못 낸다. 그 컨센서스 행은 싣지 않는다(C-1)."""
    spec = s.get("consensus") or {}
    head = spec.get("head") or []
    idx = next((i for i, h in enumerate(head) if "현재가" in str(h[0])), None)
    if idx is None:
        return []
    kept, dropped = [], []
    for r in spec.get("rows") or []:
        c = r[idx] if idx < len(r) else None
        val = c.get("t") if isinstance(c, dict) else c
        if val is None or str(val).strip() in ("", MISSING):
            dropped.append(str(r[0].get("t") if isinstance(r[0], dict) else r[0]) if r else "?")
        else:
            kept.append(r)
    spec["rows"] = kept
    return dropped


# ── 본문 텍스트 수집 ──────────────────────────────────────────────────────
def judgement_text(s):
    """LLM이 '판단'을 쓴 자리만 모은다. 뉴스 제목·캘린더 원문은 제외한다."""
    parts = [s.get("headline", ""), s.get("subtitle", ""),
             " ".join(s.get("key_points") or []),
             s.get("summary_prose", ""), s.get("sector_note", ""),
             s.get("sector_note_top", ""), s.get("sector_footnote", ""),
             s.get("cons_note", ""), s.get("cons_footnote", ""),
             s.get("s4_footnote", ""), s.get("flow_footnote", ""), s.get("s5_footnote", ""),
             s.get("source_note_1", "")]
    for r in s.get("macro_rows") or []:
        parts += [r.get("k", ""), r.get("v", "")]
    for r in s.get("map_rows") or []:
        parts += [r.get("a", ""), r.get("b", "")]
    dd = s.get("deep_dive") or {}
    parts += [dd.get("title", ""), dd.get("prose", "")]
    for r in dd.get("rows") or []:
        parts += [r.get("k", ""), r.get("v", "")]
    parts += content_judgement_parts(s)     # B안 새 슬롯(있을 때만)
    return " ".join(x for x in parts if x)


def all_slot_items(s):
    for key in ("tiles", "aux", "rate_tiles", "s4_tiles"):
        for it in s.get(key) or []:
            yield it


# ── 게이트 (지시서 §4-E) ──────────────────────────────────────────────────
def count_missing(s):
    """미확보 '항목' 수. 한 항목에 값·등락이 둘 다 비어도 1건으로 센다."""
    n = 0
    for it in all_slot_items(s):
        if it.get("value") is None:
            n += 1
        # 의도적 빈칸("", 휴장 등 '해당 없음')은 수집 실패가 아니다
        elif is_blank(it):
            continue
        # nodir 슬롯(거래대금·수급처럼 등락 개념이 없는 값)과 sub로 아랫줄을 직접 쓰는
        # 슬롯(Fear&Greed 등급 등)은 chg 없음을 미확보로 세지 않는다
        elif it.get("chg") is None and not it.get("nodir") and it.get("sub") is None:
            n += 1
    for it in s.get("sectors") or []:        # 섹터는 등락률만 쓰는 항목
        if it.get("chg") is None:
            n += 1
    return n


def null_topic_leak(s):
    """B-1. 값이 [미확보]인 대상을 본문 판단 문장에서 언급하면 막는다."""
    text = judgement_text(s)
    out = []
    for it in all_slot_items(s):
        if not is_blank(it):        # 휴장 빈칸도 '값이 없는' 것이다
            continue
        label = str(it.get("label", ""))
        for label_keys, body_words in NULL_TOPIC_WORDS:
            if not any(k in label for k in label_keys):
                continue
            hits = sorted({w for w in body_words if w in text})
            if hits:
                out.append("미확보 슬롯 '{}'를 본문이 언급: {}".format(label, ", ".join(hits)))
    return sorted(set(out))


def banned_word_leak(s):
    """폐기한 말은 본문 어디에도 못 쓴다. '시금석' -> '트리거'(2026-09-23)."""
    text = judgement_text(s)
    hits = sorted({w for w in BANNED_WORDS if w in text})
    return ["금지어 사용(대체어로 다시 쓸 것): {}".format(", ".join(hits))] if hits else []


def normalize_deep_rows(s):
    """공부섹터 3행 라벨을 근거/트리거/포인트로 맞춘다.

    옛 라벨('시금석')이 오면 갈아끼우고, 라벨이 비어 있으면 순서대로 채운다.
    """
    dd = s.get("deep_dive") or {}
    rows = dd.get("rows") or []
    notes = []
    for i, r in enumerate(rows):
        k = str(r.get("k", "")).strip()
        if not k and i < len(DEEP_ROW_LABELS):
            r["k"] = DEEP_ROW_LABELS[i]
            notes.append("공부섹터 {}행 라벨 기본값 적용: {}".format(i + 1, r["k"]))
        elif k in DEEP_ROW_RENAME:
            r["k"] = DEEP_ROW_RENAME[k]
            notes.append("공부섹터 라벨 교체: {} -> {}".format(k, r["k"]))
    return notes


def internal_leak(s):
    """B-3. 내부 사정 문자열은 본문에 못 쓴다(푸터·제목 꼬리표만 예외)."""
    text = judgement_text(s)
    hits = sorted({w for w in INTERNAL_WORDS if w in text})
    return ["내부 사정 노출: {}".format(", ".join(hits))] if hits else []


def superlative_blocks(s):
    """B-4. 최상급 표현마다 근거가 기록돼 있어야 한다. 없으면 표현을 지운다."""
    checks = s.get("superlative_checks") or []
    out = []
    for snip in superlatives(s):
        ok = False
        for c in checks:
            expr = str(c.get("expr", "")).strip()
            basis = str(c.get("basis", "")).strip()
            if expr and expr in snip and len(basis) >= 10 and not WEAK_BASIS_RE.search(basis):
                ok = True
                break
        if not ok:
            out.append("최상급 근거 미기재(삭제하거나 superlative_checks에 근거를 적을 것): …{}…".format(snip))
    return out


def superlatives(s):
    """최상급·기록 표현을 뽑는다(지시서 §4-E-6)."""
    text = judgement_text(s)
    found = []
    for p in SUPERLATIVE_PATS:
        for m in re.finditer(p, text):
            found.append(text[max(0, m.start() - 14): m.end() + 14].strip())
    return sorted(set(found))


def gate(s):
    """반환: (PASS|HOLD, [막는 사유…], [알리는 사항…]).

    막는 사유(BLOCK) = 사실관계 위반. 고치기 전에는 초안을 만들지 않는다.
    알리는 사항(WARN) = 수집 실패. 제목 꼬리표 + 푸터 MISSING으로 처리한다.
    """
    blocks, warns = [], []

    # 1) 필수 슬롯 — 막지 않고 꼬리표로 처리 (지시서 §4-E-1)
    req_tiles = [t for t in (s.get("tiles") or []) if t.get("value") is None]
    if req_tiles:
        warns.append("타일 미확보 {}건: {} → 제목 꼬리표 필요".format(
            len(req_tiles), ", ".join(t.get("label", "?") for t in req_tiles)))
    sectors = s.get("sectors") or []
    if sectors and any(x.get("chg") is None for x in sectors):
        warns.append("섹터 등락 미확보 포함 → 제목 꼬리표 필요")

    # 2) 방향 충돌
    blocks += direction_conflicts(s)
    # 3) 캘린더 날짜↔요일 정합, 고정 요일 지표
    blocks += calendar_mismatch(s)
    # 4) 확정 슬롯에 추측성 단어
    hard = " ".join(filter(None, [
        s.get("headline", ""), s.get("subtitle", ""), " ".join(s.get("key_points") or []),
    ]))
    hit = [w for w in HEDGE_WORDS if w in hard]
    if hit:
        blocks.append("제목·키포인트에 추측성 표현: {}".format(", ".join(w.strip() for w in hit)))
    # 5) 뉴스 발행일·중복
    blocks += news_issues(s)
    blocks += news_source_issues(s)
    # 6) 미확보 슬롯 언급 / 내부 사정 노출 / 최상급 근거
    blocks += null_topic_leak(s)
    blocks += internal_leak(s)
    blocks += banned_word_leak(s)
    blocks += superlative_blocks(s)

    return ("PASS" if not blocks else "HOLD"), blocks, warns


def _target_date(s):
    try:
        return datetime.strptime(s["date"], "%Y-%m-%d").date()
    except Exception:
        return None


def direction_conflicts(s):
    """본문 텍스트가 '상승/하락'을 말하는데 슬롯 부호가 반대면 잡는다."""
    out = []
    text = " ".join(filter(None, [
        s.get("headline", ""), " ".join(s.get("key_points") or []), s.get("summary_prose", ""),
    ]))
    if not text:
        return out

    up_w = ("상승", "급등", "반등", "강세", "올라", "뛰")
    dn_w = ("하락", "급락", "약세", "밀려", "내려", "떨어")

    for t in (s.get("tiles") or []):
        label, chg = t.get("label", ""), t.get("chg")
        if chg is None or not label:
            continue
        # 수급·거래대금처럼 '상승/하락'으로 서술하지 않는 타일은 건너뛴다.
        # (예: '외국인 ... 매도에 지수가 하락' 문장을 부호 충돌로 오검출하는 것을 막는다)
        if t.get("nodir"):
            continue
        parts = label.split()
        # '미국 10년물'의 검색어는 '미국'이 아니라 '10년물'이다
        key = parts[-1] if parts[0] in ("미국", "한국", "국내", "일본", "중국") and len(parts) > 1 else parts[0]
        for m in re.finditer(re.escape(key), text):
            seg = text[m.start(): m.start() + 40]
            said_up = any(w in seg for w in up_w)
            said_dn = any(w in seg for w in dn_w)
            if said_up and chg < -FLAT_EPS:
                out.append("방향 충돌: '{}' 문장은 상승인데 슬롯은 {:+.2f}%".format(key, chg))
            elif said_dn and chg > FLAT_EPS:
                out.append("방향 충돌: '{}' 문장은 하락인데 슬롯은 {:+.2f}%".format(key, chg))
    return sorted(set(out))


def calendar_rows(s):
    rows = list(s.get("calendar") or [])
    for g in (s.get("calendar_groups") or []):
        rows += list(g.get("rows") or [])
    return rows


def calendar_mismatch(s):
    out, td = [], _target_date(s)
    if not td:
        return out
    for row in calendar_rows(s):
        d, txt = str(row.get("d", "")), str(row.get("t", ""))
        m = re.match(r"(\d{1,2})/(\d{1,2})\((.)\)", d)
        if not m:
            continue
        mm, dd, wd = int(m.group(1)), int(m.group(2)), m.group(3)
        year = td.year + (1 if (td.month == 12 and mm == 1) else 0)
        try:
            real = date(year, mm, dd)
        except ValueError:
            out.append("캘린더 날짜 없음: {}".format(d))
            continue
        real_wd = WEEKDAY_KO[real.weekday()]
        if real_wd != wd:
            out.append("캘린더 요일 불일치: {} → 실제 {}요일".format(d, real_wd))
            continue
        for keys, need in FIXED_WEEKDAY:                # B-2 고정 발표 요일
            if any(k in txt for k in keys) and real_wd != need:
                out.append("발표 요일 오류: '{}'는 {}요일 발표인데 {}에 적혔다".format(
                    next(k for k in keys if k in txt), need, d))
    return out


def _tokens(t):
    t = re.sub(r"\([^)]*\)", " ", str(t))
    return {w for w in re.split(r"[^0-9A-Za-z가-힣%]+", t) if len(w) >= 2}


def news_issues(s):
    """B-5. 발행일 범위 · URL에 박힌 날짜 · 같은 사건 중복."""
    out, td = [], _target_date(s)
    items = s.get("news") or []
    if not td:
        return out

    parsed = []
    for n in items:
        title, url = str(n.get("title", "")), str(n.get("url", ""))
        raw = str(n.get("date", "")).strip()
        m = re.match(r"(\d{1,2})/(\d{1,2})$", raw)
        nd = None
        if not m:
            out.append("뉴스 발행일 확인 불가: {}".format(title[:24]))
        else:
            try:
                nd = date(td.year, int(m.group(1)), int(m.group(2)))
            except ValueError:
                out.append("뉴스 발행일 형식 오류: {}".format(raw))
        if nd and (nd < td - timedelta(days=1) or nd > td):
            out.append("뉴스 발행일 범위 밖({}): {}".format(raw, title[:24]))

        u = re.search(r"/(20\d{2})/(\d{1,2})/(\d{1,2})(?:/|-)", url)
        if u and nd:
            try:
                ud = date(int(u.group(1)), int(u.group(2)), int(u.group(3)))
            except ValueError:
                ud = None
            if ud and ud != nd:
                out.append("URL 날짜와 표기 발행일 불일치({} vs {}): {}".format(
                    ud.isoformat(), raw, title[:24]))
        parsed.append((title, _tokens(title)))

    for i in range(len(parsed)):
        for j in range(i + 1, len(parsed)):
            a, b = parsed[i][1], parsed[j][1]
            if not a or not b:
                continue
            jac = len(a & b) / float(len(a | b))
            if jac >= 0.5:
                out.append("뉴스 중복 의심({:.0%} 일치): '{}' ↔ '{}'".format(
                    jac, parsed[i][0][:20], parsed[j][0][:20]))
    return out


# ── 발행 장부 (2026-12-23) ────────────────────────────────────────────────
# 직전 발행분 레벨을 장부(ledger.json)에 남기고, '전일 대비'는 코드가 그 레벨로 계산한다.
# LLM은 당일 레벨만 채운다. 장부는 미국·국내 두 시장이 한 파일을 이어 쓴다.
# 루틴이 Drive 장부 폴더의 가장 최근 파일을 내려받아 --prev로 넘기고,
# 초안을 만든 뒤 출력 폴더의 ledger.json을 새 파일로 올린다.
LEDGER_KEEP = 30                         # 장부에 남기는 최근 회차 수(두 시장 합)
LEDGER_MAX_GAP_DAYS = 6                  # 직전 회차가 이보다 오래되면 연쇄 계산을 건너뛴다
DERIVED_LABELS = ("원/달러", "WTI")       # 등락률을 코드 값으로 덮어쓰는 타일
CHECK_TOL = {"%": 0.06, "bp": 0.6}       # 표기 반올림 허용치
FX_GAP_WARN_PCT = 0.30                   # 같은 날 미국·국내 메일 원/달러 차이 경고선
FLOW_RESIDUAL_WARN = 3000                # 외국인+기관+개인 합 경고선(억원)
FLOW_LABELS = ("외국인", "기관", "개인")


def num(v):
    """'1,336.81' '$84.52' '5.011%' '+16bp' '11.3조' -> float. 못 읽으면 None."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"[-+]?\d[\d,]*(?:\.\d+)?", str(v))
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def load_ledger(path):
    if not path or not os.path.exists(path):
        return None
    with open(path, encoding="utf-8-sig") as f:
        led = json.load(f)
    if isinstance(led, dict) and "entries" not in led:   # 한 회차만 담긴 파일도 받는다
        led = {"entries": [led]}
    return led


def _entry_date(e):
    try:
        return datetime.strptime(str(e.get("date")), "%Y-%m-%d").date()
    except Exception:
        return None


def prev_entry(led, s):
    """대상일보다 앞선 가장 최근 회차. 같은 날 재실행이면 그날 것은 건너뛴다."""
    td = _target_date(s)
    if not led or not td:
        return None
    cands = [e for e in led.get("entries", []) if e.get("market") == s.get("market")
             and _entry_date(e) and _entry_date(e) < td]
    return max(cands, key=_entry_date) if cands else None


def same_day_entry(led, s, market=None):
    td = _target_date(s)
    if not led or not td:
        return None
    for e in led.get("entries", []):
        if _entry_date(e) == td and (market is None or e.get("market") == market):
            return e
    return None


def levels_of(s):
    out = {}
    for it in all_slot_items(s):
        lab = str(it.get("label", ""))
        v = num(it.get("value"))
        if lab and v is not None and lab not in out:
            out[lab] = {"v": v, "chg": it.get("chg"), "unit": it.get("unit", "%")}
    return out


def _spread_bp(s):
    """2s10s를 10년물·2년물 레벨로 계산한다(bp)."""
    t10 = _find(s.get("tiles"), "10년물") or _find(s.get("rate_tiles"), "10년물")
    t2 = _find(s.get("rate_tiles"), "2년물")
    a, b = num(t10 and t10.get("value")), num(t2 and t2.get("value"))
    if a is None or b is None:
        return None
    return round((a - b) * 100, 1)


def fg_of(s):
    t = _find(s.get("tiles"), "Fear&Greed", "F&G")
    return num(t.get("value")) if t else None


def _expected_chg(cur, prev, unit):
    if cur is None or prev is None:
        return None
    if unit == "bp":
        return round((cur - prev) * 100, 1)
    if prev == 0:
        return None
    return round((cur / prev - 1) * 100, 2)


def _prose_parts(s):
    """판단 문장 전체(요약·키포인트·매크로·관전·공부섹터)."""
    parts = [s.get("headline", ""), s.get("subtitle", ""), s.get("summary_prose", ""),
             s.get("sector_note", ""), s.get("cons_note", "")]
    parts += list(s.get("key_points") or [])
    parts += [r.get("v", "") for r in (s.get("macro_rows") or [])]
    parts += ["{} {}".format(r.get("a", ""), r.get("b", "")) for r in (s.get("map_rows") or [])]
    dd = s.get("deep_dive") or {}
    parts += [dd.get("prose", "")] + [r.get("v", "") for r in (dd.get("rows") or [])]
    return [p for p in parts if p]


OTHER_SUBJECTS = ("코스피", "코스닥", "S&P", "나스닥", "다우", "SOX", "반도체", "업종", "엑슨", "XLE")
PROSE_KEYS = {"원/달러": ("원/달러", "환율"), "WTI": ("WTI", "유가")}


def prose_pct_after(text, keys, window=30):
    """키워드 뒤 window자 안의 첫 'n.nn%' 값들(절대값)."""
    out = []
    for k in keys:
        for m in re.finditer(re.escape(k), text):
            seg = text[m.end():m.end() + window].split("\n")[0]
            p = re.search(r"([-+]?\d+(?:\.\d+)?)\s*%", seg)
            if not p or "%p" in seg[p.start():p.end() + 1]:
                continue
            if any(w in seg[:p.start()] for w in OTHER_SUBJECTS):   # 다른 지표의 %
                continue
            out.append(abs(float(p.group(1))))
    return out


def apply_ledger(s, led, cross=None):
    """장부로 회차·전일 대비를 계산해 slots를 고치고, 연쇄 검사 사유를 돌려준다.

    반환: (notes, blocks, warns)
    """
    notes, blocks, warns = [], [], []
    if led is None:
        if not s.get("issue_no"):
            warns.append("장부 없음: 회차 번호 미표기, 전일 대비 연쇄 검사 건너뜀")
        else:
            warns.append("장부 없음: 전일 대비 연쇄 검사 건너뜀")
        return notes, blocks, warns

    td = _target_date(s)
    if not td:
        warns.append("slots에 date(YYYY-MM-DD)가 없어 장부를 쓸 수 없음")
        return notes, blocks, warns

    prev = prev_entry(led, s)
    today = same_day_entry(led, s, s.get("market"))

    # 1) 회차 번호: 같은 날 재실행이면 그 번호, 아니면 직전 +1
    want = None
    if today and today.get("issue_no"):
        want = int(today["issue_no"])
    elif prev and prev.get("issue_no"):
        want = int(prev["issue_no"]) + 1
    if want is not None:
        given = s.get("issue_no")
        if str(given or "") != str(want):
            notes.append("회차 번호: {} -> {} (장부)".format(given if given else "공란", want))
        s["issue_no"] = want

    if not prev:
        warns.append("장부에 직전 회차 없음: 전일 대비 연쇄 검사 건너뜀")
        return notes, blocks, warns
    gap = (td - _entry_date(prev)).days
    if gap > LEDGER_MAX_GAP_DAYS:
        warns.append("직전 회차가 {}일 전({}): 전일 대비 연쇄 검사 건너뜀".format(gap, prev.get("date")))
        return notes, blocks, warns

    plev = prev.get("levels") or {}
    text = "\n".join(_prose_parts(s))

    # 2) 타일 등락률: 원/달러·WTI는 코드 값으로 덮어쓰고, 나머지는 대조만 한다
    for it in all_slot_items(s):
        lab = str(it.get("label", ""))
        unit = it.get("unit", "%")
        if it.get("nodir") or lab not in plev or unit not in CHECK_TOL or "2s10s" in lab:
            continue
        exp = _expected_chg(num(it.get("value")), plev[lab].get("v"), unit)
        if exp is None:
            continue
        got = it.get("chg")
        off = got is None or abs(float(got) - exp) > CHECK_TOL[unit]
        if any(d in lab for d in DERIVED_LABELS):
            if off:
                notes.append("{} 전일 대비: {} -> {:+.2f}{} (장부 {} {} 기준)".format(
                    lab, got, exp, unit, prev.get("date"), plev[lab].get("v")))
            it["chg"] = exp
            # 본문에 고치기 전 값이 남았는지
            keys = next((v for k, v in PROSE_KEYS.items() if k in lab), ())
            tol = CHECK_TOL[unit] if it.get("digits", 2) >= 2 else 0.06
            bad = sorted({p for p in prose_pct_after(text, keys) if abs(p - abs(exp)) > tol})
            if bad:
                blocks.append("본문 {} 등락 {}%가 코드 계산 {:+.2f}%와 다름(직전 회차 {} 대비): 고쳐 쓸 것".format(
                    lab, ", ".join("{:g}".format(b) for b in bad), exp, plev[lab].get("v")))
        elif off:
            sign_flip = got is not None and exp * float(got) < 0 and abs(exp) > CHECK_TOL[unit]
            msg = "{} 전일 대비 {}{}가 직전 회차 레벨({} {}) 기준 {:+.2f}{}와 다름".format(
                lab, got, unit, prev.get("date"), plev[lab].get("v"), exp, unit)
            (blocks if sign_flip else warns).append(msg + (" (부호 반대)" if sign_flip else ""))

    # 3) Fear&Greed '전일' 값
    pfg = prev.get("fg")
    if pfg is not None:
        for m in re.finditer(r"(?:Fear&Greed|F&G|공포·탐욕)[^\n]{0,40}?(?:전일|직전 거래일|전 거래일)\s*(\d{1,3})", text):
            if int(m.group(1)) != int(pfg):
                blocks.append("Fear&Greed 전일 값 {}이 직전 회차({}) {}과 다름".format(
                    m.group(1), prev.get("date"), int(pfg)))
        s["_fg_prev"] = int(pfg)

    # 4) 2s10s: 레벨은 10년물-2년물로 코드가 계산
    sp = _spread_bp(s)
    if sp is not None:
        t = _find(s.get("rate_tiles"), "2s10s")
        psp = prev.get("s2s10")
        if t is not None:
            newv = "{:+.0f}bp".format(sp) if abs(sp - round(sp)) < 0.05 else "{:+.1f}bp".format(sp)
            newc = round(sp - psp, 1) if psp is not None else t.get("chg")
            if (t.get("value"), t.get("chg")) != (newv, newc):
                notes.append("2s10s: {} {} -> {} {} (10년물-2년물)".format(
                    t.get("value"), t.get("chg"), newv, newc))
            t["value"], t["chg"], t["unit"] = newv, newc, "bp"
        for m in re.finditer(r"2s10s[^\n]{0,20}?([-+]?\d+(?:\.\d+)?)\s*bp", text):
            if abs(float(m.group(1)) - sp) > 0.6:
                blocks.append("본문 2s10s {}bp가 10년물-2년물 {:+.1f}bp와 다름".format(m.group(1), sp))

    # 5) 같은 날 반대편 메일과 원/달러 차이
    if cross:
        other = same_day_entry(cross, s, "kr" if s.get("market") == "us" else "us")
        mine = _find(s.get("tiles"), "원/달러")
        if other and mine and num(mine.get("value")) and "원/달러" in (other.get("levels") or {}):
            a, b = num(mine.get("value")), other["levels"]["원/달러"]["v"]
            gap_pct = abs(a / b - 1) * 100
            if gap_pct > FX_GAP_WARN_PCT:
                warns.append("같은 날 원/달러 {} vs {} 메일 {} ({:.2f}% 차이): 기준 시점 표기 확인".format(
                    mine.get("value"), other.get("market"), "{:,.2f}".format(b), gap_pct))

    return notes, list(dict.fromkeys(blocks)), list(dict.fromkeys(warns))


def flow_checks(s):
    """국내 수급 3주체: 합 잔차, 100억 단위 반올림 의심."""
    warns = []
    if s.get("market") != "kr":
        return warns
    vals = {}
    for lab in FLOW_LABELS:
        t = _find(s.get("tiles"), lab)
        if t and t.get("chg") is not None:
            vals[lab] = float(t["chg"])
    if len(vals) == 3:
        res = sum(vals.values())
        if abs(res) > FLOW_RESIDUAL_WARN:
            warns.append("수급 3주체 합 {:+,.0f}억원: 기타법인이 반대로 {:,.0f}억원을 해야 성립, 출처 확인".format(
                res, abs(res)))
    rounded = [k for k, v in vals.items() if abs(v) >= 1000 and v % 100 == 0]
    if len(rounded) >= 2:
        warns.append("수급 100억 단위 딱 떨어짐({}): 추정치 의심, 원자료 확인".format(", ".join(rounded)))
    return warns


# ── 수급 시점 표기 (2026-12-24 가안) ──────────────────────────────────
# 국내 메일 수급 3칸은 16:10 잠정치이고, 다음 날 아침 미국 메일의 '외국인 순매수 (전일 코스피)'는
# 장 마감 후 다시 갱신된 확정치다. 두 메일이 같은 날 수급을 다른 값으로 싣는 일이 생기므로
#   - 국내 타일 아랫줄에 '잠정', 수급표 각주에 기준 시각을 붙이고
#   - 미국 타일 아랫줄에 '확정'을 붙이고, 장부의 같은 날 국내 회차 외국인 값과 다르면
#     섹션 4 각주 한 줄과 NOTE를 코드가 만든다(LLM은 쓰지 않는다).
# 국내 회차의 시트 갱신시각(flow_asof)은 장부 flows_asof에, 미국 회차의 확정치는 kr_flow_final에 남긴다.
FLOW_TAG_KR, FLOW_TAG_US = "잠정", "확정"


def flow_asof_hm(s):
    """flow_asof('2026-12-24 16:10 KST', '16:10' 등)에서 HH:MM만 뽑는다."""
    m = re.search(r"(?<!\d)(\d{1,2}):(\d{2})(?!\d)", str(s.get("flow_asof") or ""))
    if not m or int(m.group(1)) > 23:
        return None
    return "{:02d}:{}".format(int(m.group(1)), m.group(2))


def _tag_sub(t, tag):
    sub = str(t.get("sub") or "")
    if not sub or tag in sub:
        return False
    t["sub"] = "{} · {}".format(sub, tag)
    return True


def us_flow_tile(s):
    """미국 메일 섹션 4의 '외국인 순매수 (전일 코스피)' 타일(값이 있을 때만)."""
    if s.get("market", "us") != "us":
        return None
    for t in s.get("s4_tiles") or []:
        if "외국인" in str(t.get("label", "")) and not is_blank(t) and num(t.get("chg")) is not None:
            return t
    return None


def _krw(v):
    return "{:+,.0f}억원".format(v)


def apply_flow_basis(s, led, cross):
    """수급 타일에 잠정·확정을 붙이고, 미국 회차에서 국내 잠정치와 다르면 각주를 만든다. NOTE 목록을 돌려준다."""
    notes = []
    if s.get("market") == "kr":
        n = sum(1 for lab in FLOW_LABELS
                if _find(s.get("tiles"), lab) and not is_blank(_find(s.get("tiles"), lab))
                and _tag_sub(_find(s.get("tiles"), lab), FLOW_TAG_KR))
        if not n:
            return notes
        hm = flow_asof_hm(s)
        line = ("수급 금액은 {} 기준 잠정치다. 장 마감 후 확정치는 다음 날 아침 미국장 마감 메일에 싣는다."
                .format(hm) if hm else
                "수급 금액은 장 마감 직후 잠정치다. 장 마감 후 확정치는 다음 날 아침 미국장 마감 메일에 싣는다.")
        if "잠정치" not in str(s.get("flow_footnote") or ""):
            s["flow_footnote"] = (str(s.get("flow_footnote") or "").strip() + " " + line).strip()
        notes.append("수급 타일 {}칸에 '잠정' 표기, 수급표 각주에 기준 시각({})".format(n, hm or "시각 없음"))
        return notes

    t = us_flow_tile(s)
    if not t:
        return notes
    _tag_sub(t, FLOW_TAG_US)
    kr = None
    for L in (cross, led):
        kr = same_day_entry(L, s, market="kr")
        if kr:
            break
    kv = num(((kr or {}).get("flows") or {}).get("외국인"))
    if kv is None:
        notes.append("수급 각주 건너뜀: 장부에 같은 날 국내 회차 외국인 값 없음")
        return notes
    uv = float(num(t.get("chg")))
    if round(kv) == round(uv):
        notes.append("수급 각주 없음: 국내 잠정치와 확정치 같음({})".format(_krw(uv)))
        return notes
    md = _md(kr.get("date")) or str(kr.get("date"))
    hm = kr.get("flows_asof")
    prov = "{} 잠정치".format(hm) if hm else "잠정치"
    flip = ""
    if kv * uv < 0:
        flip = ", {}→{}".format("순매도" if kv < 0 else "순매수", "순매수" if uv > 0 else "순매도")
    line = ("외국인 순매수(전일 코스피)는 장 마감 후 확정치다. {} 국내장 마감 메일에는 {} {}으로 실렸다"
            "(확정 {}{}).".format(md, prov, _krw(kv), _krw(uv), flip))
    if "장 마감 후 확정치" not in str(s.get("s4_footnote") or ""):
        s["s4_footnote"] = (str(s.get("s4_footnote") or "").strip() + " " + line).strip()
    notes.append("수급 각주: 국내 {} {} -> 확정 {}{}".format(md, _krw(kv), _krw(uv), flip))
    return notes


def ledger_entry(s):
    e = {"market": s.get("market", "us"), "date": s.get("date"),
         "issue_no": s.get("issue_no") or None, "levels": levels_of(s)}
    fg = fg_of(s)
    if fg is not None:
        e["fg"] = fg
    sp = _spread_bp(s)
    if sp is not None:
        e["s2s10"] = sp
    e.update(content_ledger_fields(s))      # B안: trigger·calendar·key_catalysts·flows
    return e


def warn_records(warns):
    """주간 요약이 셀 수 있도록 WARN 줄을 {kind, check, msg}로 남긴다.
    kind: '내용'([내용] 검사) 또는 '기타'(장부·환율·수급·수집 실패). check: 사유 이름(메시지 앞부분)."""
    recs = []
    for w in warns or []:
        kind, msg = ("내용", w[len("[내용] "):]) if w.startswith("[내용] ") else ("기타", w)
        m = re.match(r"\s*([^:(']+)", msg)
        check = re.sub(r"[+-]?\d[\d,.]*%?", "n", (m.group(1) if m else msg)).strip()[:40]
        recs.append({"kind": kind, "check": check, "msg": msg[:200]})
    return recs


def write_ledger(led, s, path, warns=None):
    entries = [e for e in (led or {}).get("entries", [])
               if not (e.get("market") == s.get("market") and e.get("date") == s.get("date"))]
    e = ledger_entry(s)
    e["content_gate"] = CONTENT_GATE
    e["warns"] = warn_records(warns)
    entries.append(e)
    entries.sort(key=lambda e: (str(e.get("date")), str(e.get("market"))))
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"entries": entries[-LEDGER_KEEP:]}, f, ensure_ascii=False, indent=1)


# ── 뉴스 출처 (2026-12-23) ────────────────────────────────────────────────
NEWS_DOMAINS = (
    # 해외
    "reuters.com", "bloomberg.com", "bnnbloomberg.ca", "cnbc.com", "wsj.com", "ft.com",
    "marketwatch.com", "apnews.com", "barrons.com", "investing.com", "finance.yahoo.com",
    "nasdaq.com", "nytimes.com", "axios.com", "economist.com", "nikkei.com", "asia.nikkei.com",
    # 국내
    "yna.co.kr", "yonhapnewstv.co.kr", "hankyung.com", "mk.co.kr", "edaily.co.kr", "mt.co.kr",
    "news.mt.co.kr", "sedaily.com", "chosun.com", "joongang.co.kr", "donga.com", "hani.co.kr",
    "khan.co.kr", "newsis.com", "news1.kr", "etnews.com", "thebell.co.kr", "asiae.co.kr",
    "heraldcorp.com", "fnnews.com", "ajunews.com", "inews24.com", "zdnet.co.kr", "ddaily.co.kr",
    "thelec.kr", "dt.co.kr", "einfomax.co.kr", "hankookilbo.com", "kmib.co.kr", "seoul.co.kr",
    "munhwa.com", "kbs.co.kr", "imbc.com", "sbs.co.kr", "ytn.co.kr", "mbn.co.kr", "wowtv.co.kr",
    "newspim.com", "bizwatch.co.kr",
)
HANGUL_RE = re.compile(r"[가-힣]")


def _domain(url):
    m = re.match(r"https?://([^/?#]+)", str(url or ""))
    host = (m.group(1) if m else "").lower().split(":")[0]
    return host[4:] if host.startswith("www.") else host


def news_source_issues(s):
    out = []
    for n in s.get("news") or []:
        title, host = str(n.get("title", "")), _domain(n.get("url"))
        if host and not any(host == d or host.endswith("." + d) for d in NEWS_DOMAINS):
            out.append("뉴스 출처 목록 밖({}): {} → 빼거나 주요 매체 기사로 바꿀 것".format(host, title[:24]))
        if title and not HANGUL_RE.search(title):
            out.append("뉴스 제목을 한국어로 옮겨 적을 것: {}".format(title[:30]))
    return out


# ── 내용 품질 (2026-12-23 B안) ────────────────────────────────────────────
# 새 슬롯: catalysts · yesterday_results · trigger_check · surprise · carry_in · flow_insight
#         (+ 장부용 trigger · key_catalysts)
# 장부 필드: trigger · calendar · key_catalysts · flows
# 검사 결과는 (승격 대상 여부, 문장) 쌍으로 모았다가 CONTENT_GATE에 따라 WARN/BLOCK으로 나눈다.
CAUSE_INDEX_PCT = 1.5                    # 지수 ±1.5% 이상이면 원인 필수
CAUSE_STOCK_PCT = 5.0                    # 종목 ±5% 이상이면 원인 필수
CAUSE_STOCK_TOP = 3                      # 종목은 절댓값 상위 3개까지만
UNCONFIRMED_CAUSE = "원인 미확인"
UNCONFIRMED_RESULT = "결과 미확인"
CAUSE_INDEX = {                           # 원인 필수 대상 지수(타일 라벨) -> catalysts target에서 받는 이름
    "S&P 500": ("S&P 500", "S&P500", "S&P"),
    "나스닥": ("나스닥", "NASDAQ", "Nasdaq"),
    "다우존스": ("다우존스", "다우"),
    "필라델피아 반도체": ("필라델피아 반도체", "SOX", "필라델피아반도체"),
    "코스피": ("코스피", "KOSPI"),
    "코스닥": ("코스닥", "KOSDAQ"),
}
# 원인 출처로 받는 곳: 뉴스 허용 목록 + 공시·의회·정부·발표 기관 원문 + 회사 보도자료
CAUSE_EXTRA_DOMAINS = (
    "dart.fss.or.kr", "kind.krx.co.kr", "krx.co.kr", "sec.gov", "congress.gov", "house.gov",
    "senate.gov", "whitehouse.gov", "federalregister.gov", "bea.gov", "bls.gov", "census.gov",
    "federalreserve.gov", "treasury.gov", "commerce.gov", "bis.gov", "ustr.gov", "fred.stlouisfed.org",
    "customs.go.kr", "bok.or.kr", "motie.go.kr", "moef.go.kr", "fsc.go.kr", "korea.kr",
    "prnewswire.com", "businesswire.com", "globenewswire.com",
)
CAUSE_IR_PREFIXES = ("investor.", "investors.", "ir.", "newsroom.")
VERDICTS = ("상회", "부합", "하회", "판정 불가", UNCONFIRMED_RESULT, "발표 전", "연기", "취소", "확인")
TRIGGER_VERDICTS = ("충족", "미충족", "이월", "판정 불가")
SURPRISE_TOL_PCT = {"eps": 2.0, "revenue": 0.5}   # 실적: 예상 대비 상대 오차(%) 안이면 부합
MACRO_TOL_PCT_UNIT = 0.1                 # %·%p 단위 지표: 0.1%p 안이면 부합(그 밖의 단위는 tol을 슬롯에 준다)
NO_RESULT_WORDS = ("휴장", "폐장", "휴일", "만기")   # 결과를 보고할 대상이 아닌 일정
CAL_STOP = {"미국", "한국", "국내", "중국", "일본", "유로존", "발표", "예정", "결과", "지표", "경제",
            "증시", "한국시간", "동향", "전년비", "전월비", "연율", "ET", "KST", "PM", "AM"}
OVERSEAS_EVENT_RE = re.compile(r"미국|유로|유럽|ECB|FOMC|연준|파월|영국|독일|캐나다|BOE")   # 한국시간 저녁 이후 발표
LEDGER_CAL_MAX = 12                      # 장부에 남기는 일정 항목 수
LEDGER_TEXT_MAX = 160                    # 장부 문자열 길이 상한


def _cut(t, n=LEDGER_TEXT_MAX):
    t = re.sub(r"\s+", " ", str(t or "")).strip()
    return t if len(t) <= n else t[:n - 1] + "…"


def _norm(t):
    return re.sub(r"\s+", "", str(t or "")).lower()


def _md(iso):
    """'2026-12-21' -> '12/21'. 다른 형식이면 그대로."""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})$", str(iso or "").strip())
    return "{}/{}".format(m.group(2), m.group(3)) if m else str(iso or "")


def _cal_date(d, td):
    """'12/23(수)'·'12/23'·'2026-12-23' -> date. 연도는 대상일 기준(12월↔1월 넘김 보정)."""
    d = str(d or "").strip()
    m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})", d)
    try:
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = re.match(r"(\d{1,2})/(\d{1,2})", d)
        if not m or not td:
            return None
        mm, dd = int(m.group(1)), int(m.group(2))
        year = td.year + (1 if (td.month == 12 and mm == 1) else -1 if (td.month == 1 and mm == 12) else 0)
        return date(year, mm, dd)
    except ValueError:
        return None


def _strong_tokens(t):
    toks = set(re.findall(r"[A-Za-z]{2,}|[가-힣]{2,}", str(t or "")))
    return {x for x in toks if x not in CAL_STOP and x.upper() not in CAL_STOP}


def _as_list(v):
    if v is None:
        return []
    return list(v) if isinstance(v, list) else [v]


def _blank(v):
    return v is None or str(v).strip() in ("", MISSING)


CAUSE_BASIS_ORIGINAL = "원문"  # catalysts[].basis: "원문" | "검색 요약"


def _is_unconfirmed(c):
    return UNCONFIRMED_CAUSE in str(c.get("status") or "") or UNCONFIRMED_CAUSE in str(c.get("cause") or "")


def _cause_host_ok(url):
    host = _domain(url)
    if not host:
        return True
    if any(host == d or host.endswith("." + d) for d in NEWS_DOMAINS + CAUSE_EXTRA_DOMAINS):
        return True
    return host.startswith(CAUSE_IR_PREFIXES)


def content_judgement_parts(s):
    """새 슬롯 중 '판단'이 들어가는 글(게이트 단어 검사 대상). 슬롯이 없으면 빈 목록."""
    parts = []
    for c in _as_list(s.get("catalysts")):
        if isinstance(c, dict):
            parts += [str(c.get("cause") or ""), str(c.get("sector_cause") or "")]
    tc = s.get("trigger_check")
    if isinstance(tc, dict):
        parts.append(str(tc.get("evidence") or ""))
    for c in _as_list(s.get("carry_in")):
        if isinstance(c, dict):
            parts += [str(c.get("item") or ""), str(c.get("status_now") or "")]
    return [p for p in parts if p]


# ── 판정 계산 (surprise · yesterday_results) ───────────────────────────────
def judge_row(r, missing_word):
    """실제·예상으로 판정을 계산한다. 반환 (판정, 표시용 꼬리, 계산했는지)."""
    a_raw, e_raw = r.get("actual"), r.get("expected")
    if _blank(a_raw) or str(a_raw).strip() == "발표 전":
        v = "발표 전" if str(a_raw or "").strip() == "발표 전" else missing_word
        given = str(r.get("verdict") or "").strip()
        if given in ("연기", "취소"):
            v = given
        return v, "", True
    a, e = num(a_raw), num(e_raw)
    if a is None or e is None or _blank(e_raw) or "미확인" in str(e_raw):
        return "판정 불가", "", True
    metric = str(r.get("metric") or "").lower()
    if str(r.get("kind") or "") == "earnings" or metric in SURPRISE_TOL_PCT:
        if e == 0:
            return "판정 불가", "", True
        tol = SURPRISE_TOL_PCT.get(metric, SURPRISE_TOL_PCT["eps"])
        rel = (a / e - 1) * 100
        v = "부합" if abs(rel) <= tol else ("상회" if rel > 0 else "하회")
        return v, "({:+.1f}%)".format(rel), True
    tol = r.get("tol")
    if tol is None:
        unit = str(r.get("unit") or "")
        if "%" in unit or "%" in str(a_raw):
            tol = MACRO_TOL_PCT_UNIT
    if tol is None:                        # 단위 한 칸을 모르면 슬롯 판정을 그대로 둔다
        given = str(r.get("verdict") or "").strip()
        return (given if given in VERDICTS else "판정 불가"), "", False
    diff = a - e
    v = "부합" if abs(diff) <= float(tol) + 1e-9 else ("상회" if diff > 0 else "하회")
    return v, "", True


def apply_verdicts(rows, label, missing_word):
    notes = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        v, tail, computed = judge_row(r, missing_word)
        given = str(r.get("verdict") or "").strip()
        if computed and given and given.split("(")[0] != v:
            notes.append("{} 판정 교체: '{}' {} -> {} (실제 {} · 예상 {})".format(
                label, r.get("item") or r.get("event"), given, v, r.get("actual"), r.get("expected")))
        r["_verdict"] = v + tail
    return notes


def prepare_content(s):
    """렌더 전에 새 슬롯을 다듬는다. 슬롯이 없으면 아무것도 바꾸지 않는다."""
    notes = []
    if s.get("surprise"):
        notes += apply_verdicts(_as_list(s["surprise"]), "예상 대비", "판정 불가")
    if s.get("yesterday_results"):
        notes += apply_verdicts(_as_list(s["yesterday_results"]), "어제 일정 결과", UNCONFIRMED_RESULT)
    tc = s.get("trigger_check")
    if isinstance(tc, dict) and tc:
        dd = s.setdefault("deep_dive", {})
        rows = dd.setdefault("rows", [])
        if any(str(r.get("k", "")).strip() == "지난 트리거" for r in rows):
            notes.append("trigger_check와 공부섹터 '지난 트리거' 행이 둘 다 있음: 행을 그대로 쓴다")
        else:
            rows.insert(0, {"k": "지난 트리거", "v": trigger_check_text(tc)})
    return notes


def trigger_check_text(tc):
    head = "{} 트리거".format(_md(tc.get("prev_date"))) if tc.get("prev_date") else "직전 트리거"
    if tc.get("prev_trigger"):
        head += "({})".format(tc["prev_trigger"])
    out = "{}: {}".format(head, tc.get("verdict") or MISSING)
    if tc.get("evidence"):
        out += ". {}".format(tc["evidence"])
    return out


# ── 장부 필드 ─────────────────────────────────────────────────────────────
def calendar_items(s):
    """calendar_groups(엔터 묶음 제외)에서 결과를 보고할 일정만 뽑는다. ' · '로 묶인 행은 나눈다."""
    td, out = _target_date(s), []
    for g in s.get("calendar_groups") or []:
        if "엔터" in str(g.get("group", "")):
            continue
        for r in g.get("rows") or []:
            if r.get("result") is False:
                continue
            d = _cal_date(r.get("d"), td)
            txt = str(r.get("t", ""))
            if not d or not txt or any(w in txt for w in NO_RESULT_WORDS):
                continue
            kst = r.get("kst")
            if not kst:
                m = re.search(r"한국시간\s*(\d{1,2}):(\d{2})", txt)
                kst = "{:02d}:{}".format(int(m.group(1)), m.group(2)) if m else None
            for part in [p.strip() for p in re.split(r"\s·\s", txt) if p.strip()]:
                it = {"date": d.isoformat(), "event": _cut(part, 80)}
                if kst:
                    it["kst"] = kst
                out.append(it)
    return out[:LEDGER_CAL_MAX]


def trigger_of(s):
    t = s.get("trigger")
    if isinstance(t, dict) and t.get("text"):
        out = {"text": _cut(t["text"], 300)}
        for k in ("due", "metric", "threshold"):
            if t.get(k):
                out[k] = t[k]
        return out
    if isinstance(t, str) and t.strip():
        return {"text": _cut(t, 300)}
    for r in (s.get("deep_dive") or {}).get("rows") or []:     # 예전 슬롯: 공부섹터 '트리거' 행
        if str(r.get("k", "")).strip() == "트리거" and str(r.get("v", "")).strip():
            return {"text": _cut(r["v"], 300)}
    return None


def key_catalysts_of(s):
    kc = [_cut(x) for x in _as_list(s.get("key_catalysts")) if str(x).strip()]
    if not kc:
        for c in _as_list(s.get("catalysts")):
            if isinstance(c, dict) and not _is_unconfirmed(c) and str(c.get("cause") or "").strip():
                kc.append(_cut("{}: {}".format(c.get("target", ""), c["cause"])))
    return kc[:3]


def flows_of(s):
    if s.get("market") != "kr":
        return None
    out = {}
    for lab in FLOW_LABELS:
        t = _find(s.get("tiles"), lab)
        if t and t.get("chg") is not None and not is_blank(t):
            out[lab] = float(t["chg"])
    fi = s.get("flow_insight") if isinstance(s.get("flow_insight"), dict) else {}
    kq = fi.get("kosdaq") if isinstance(fi.get("kosdaq"), dict) else None
    if kq:
        out["코스닥"] = {k: float(v) for k, v in kq.items() if k in FLOW_LABELS and v is not None}
    return out or None


def content_ledger_fields(s):
    e = {}
    t = trigger_of(s)
    if t:
        e["trigger"] = t
    cal = calendar_items(s)
    if cal:
        e["calendar"] = cal
    kc = key_catalysts_of(s)
    if kc:
        e["key_catalysts"] = kc
    fl = flows_of(s)
    if fl:
        e["flows"] = fl
        hm = flow_asof_hm(s)
        if hm:
            e["flows_asof"] = hm                # 가안: 국내 수급 잠정치 기준 시각
    t = us_flow_tile(s)
    if t:
        e["kr_flow_final"] = {"외국인": float(num(t.get("chg")))}   # 가안: 미국 회차가 실은 확정치
    return e


# ── 검사 ─────────────────────────────────────────────────────────────────
def _done(item, market, td):
    """그 일정이 이번 회차 작성 시점에 이미 발표됐는가(한국시간 날짜 기준).

    미국 메일(대상일 D, D+1 08:00 발송): D 이하 전부, D+1은 한국시간 07:30 이전만.
    국내 메일(대상일 D, D 16:30 발송): D 미만 전부. D 당일은 한국시간 16:00 이전이면 끝난 것이고,
    시각이 없으면 해외(미국·유럽) 일정은 아직, 국내·아시아 일정은 끝난 것으로 본다.
    """
    d = _cal_date(item.get("date"), td)
    if not d or not td:
        return False
    kst = str(item.get("kst") or "")
    if market == "us":
        return d <= td or (d == td + timedelta(days=1) and kst != "" and kst <= "07:30")
    if d == td and kst == "":
        return not OVERSEAS_EVENT_RE.search(str(item.get("event") or ""))
    return d < td or (d == td and kst <= "16:00")


def _overlap(a, b):
    """강한 낱말이 하나라도 겹치는가. 한글은 앞부분이 같으면 같은 말로 본다(수출 ↔ 수출입)."""
    for x in a:
        for y in b:
            if x.lower() == y.lower() or (len(x) >= 2 and len(y) >= 2 and (x.startswith(y) or y.startswith(x))):
                return True
    return False


def _reported(item, rows, td):
    want = _strong_tokens(item.get("event"))
    d = _cal_date(item.get("date"), td)
    for r in rows:
        if not isinstance(r, dict):
            continue
        rd = _cal_date(r.get("sched_date"), td) if r.get("sched_date") else None
        if rd and d and rd != d:
            continue
        if _overlap(want, _strong_tokens("{} {}".format(r.get("event") or "", r.get("item") or ""))):
            return True
    return False


def _listed_today(item, s, td):
    want, d = _strong_tokens(item.get("event")), _cal_date(item.get("date"), td)
    for r in calendar_rows(s):
        if _cal_date(r.get("d"), td) == d and _overlap(want, _strong_tokens(r.get("t"))):
            return True
    return False


def cause_targets(s):
    """원인이 필요한 대상: [(이름, 등락, 승격 대상 여부)]. 지수 + 종목 상위 3."""
    out = []
    for t in s.get("tiles") or []:
        lab, chg = str(t.get("label", "")), t.get("chg")
        if lab in CAUSE_INDEX and chg is not None and abs(float(chg)) >= CAUSE_INDEX_PCT:
            out.append((lab, float(chg), True))
    stocks, seen = [], set()
    spec = s.get("movers") or {}
    head = spec.get("head") or []
    if head and "업종" not in str(head[0][0]):          # 국내 movers는 업종 표다
        for r in spec.get("rows") or []:
            for i in range(len(r) - 1):
                name, c = r[i], r[i + 1]
                if isinstance(name, str) and isinstance(c, dict) and c.get("chg") is not None \
                        and abs(float(c["chg"])) >= CAUSE_STOCK_PCT and name not in seen:
                    seen.add(name)
                    stocks.append((name, float(c["chg"]), True))
    # 본문 '종목명(±n.nn%)' — 표에 없는 종목(국내 시총상위 급등락 등). 글자 맞춤이라 승격하지 않는다.
    skip = {_norm(x) for x in CAUSE_INDEX} | {_norm(a) for v in CAUSE_INDEX.values() for a in v}
    sect = [_norm(re.sub(r"^(코스피|코스닥)\s", "", str(x.get("name", "")))) for x in s.get("sectors") or []]
    sect += [_norm(r[0]) for r in (spec.get("rows") or []) if r and isinstance(r[0], str)]
    text = " ".join([s.get("headline", ""), " ".join(s.get("key_points") or []), s.get("summary_prose", "")])
    for m in re.finditer(r"(?:^|[\s,·(])([가-힣A-Za-z][가-힣A-Za-z0-9&.\-]{1,19})\s?\(([+-]?\d{1,2}(?:\.\d+)?)%\)", text):
        name, chg = m.group(1), float(m.group(2))
        n = _norm(name)
        if abs(chg) < CAUSE_STOCK_PCT or abs(chg) > 30 or n in skip or name in seen \
                or any(n in x for x in sect if x):
            continue
        seen.add(name)
        stocks.append((name, chg, False))
    stocks.sort(key=lambda x: -abs(x[1]))
    return out + stocks[:CAUSE_STOCK_TOP]


def _cat_match(name, cats):
    n = _norm(name)
    names = (n,) + tuple(_norm(a) for a in CAUSE_INDEX.get(name, ()))
    for c in cats:
        t = _norm(c.get("target"))
        if t and any(x and (x == t or x in t or t in x) for x in names):
            return c
    return None


def content_checks(s, led, cross):
    """반환: [(승격 대상 여부, 문장)]. 슬롯이 없을 때도 '빠진 것'을 알린다."""
    out, td, mkt = [], _target_date(s), s.get("market")

    # 1) 큰 등락 원인
    cats = [c for c in _as_list(s.get("catalysts")) if isinstance(c, dict)]
    for name, chg, esc in cause_targets(s):
        if not _cat_match(name, cats):
            out.append((esc, "원인 없음: {} {:+.2f}% → catalysts에 원인·출처 또는 '{}'".format(
                name, chg, UNCONFIRMED_CAUSE)))
    for c in cats:
        tgt = c.get("target") or "?"
        if _is_unconfirmed(c):
            continue
        if not str(c.get("cause") or "").strip():
            out.append((True, "원인 칸 빔: {} → 원인 문장 또는 '{}'".format(tgt, UNCONFIRMED_CAUSE)))
            continue
        if not str(c.get("source") or "").strip() and not str(c.get("url") or "").strip():
            out.append((True, "원인 출처 없음: {} → 매체·날짜를 적을 것".format(tgt)))
        if c.get("url") and not _cause_host_ok(c["url"]):
            out.append((True, "원인 출처 목록 밖({}): {}".format(_domain(c["url"]), tgt)))
        if str(c.get("basis") or "").strip() != CAUSE_BASIS_ORIGINAL:
            out.append((False, "원인 원문 미확인: {} → 기사·공시 원문을 열어 원인 문장을 확인한 뒤 basis에 '{}'".format(
                tgt, CAUSE_BASIS_ORIGINAL)))

    prev = prev_entry(led, s) if led else None
    if prev and td and (td - _entry_date(prev)).days > LEDGER_MAX_GAP_DAYS:
        prev = None
    ptd = _entry_date(prev) if prev else None

    # 2) 지난 트리거
    tc = s.get("trigger_check")
    has_row = any(str(r.get("k", "")).strip() == "지난 트리거"
                  for r in (s.get("deep_dive") or {}).get("rows") or [])
    if isinstance(tc, dict) and tc and str(tc.get("verdict") or "").strip() not in TRIGGER_VERDICTS:
        out.append((True, "지난 트리거 판정 '{}'은 충족·미충족·이월·판정 불가 중 하나여야 함".format(
            tc.get("verdict") or "")))
    if prev and prev.get("trigger"):
        ptxt = str(prev["trigger"].get("text", ""))
        if not (isinstance(tc, dict) and tc) and not has_row:
            out.append((True, "지난 트리거 판정 없음: 직전 회차({}) 트리거 '{}' → trigger_check".format(
                prev.get("date"), _cut(ptxt, 50))))
        elif isinstance(tc, dict) and str(tc.get("verdict") or "").strip() == "이월":
            now = trigger_of(s)
            lost = sorted(set(re.findall(r"[A-Z]{2,}", ptxt)) - set(re.findall(r"[A-Z]{2,}", (now or {}).get("text", ""))))
            if lost:
                out.append((False, "이월한 트리거의 핵심어 {}가 오늘 트리거에서 빠짐: 바꾼 이유를 한 구절 쓸 것".format(
                    ", ".join(lost))))

    # 3) 어제 일정 결과 (같은 시장 직전 회차 + 반대편 최근 회차의 일정)
    srcs = [prev] if prev else []
    if cross and td:
        others = [e for e in cross.get("entries", []) if e.get("market") not in (None, mkt) and _entry_date(e)
                  and (_entry_date(e) <= td if mkt == "us" else _entry_date(e) < td)
                  and (td - _entry_date(e)).days <= 4]
        if others:
            srcs.append(max(others, key=_entry_date))
    due, seen_ev = [], set()
    for e in srcs:
        for it in e.get("calendar") or []:
            key = (it.get("date"), _norm(it.get("event")))
            if key in seen_ev:
                continue
            seen_ev.add(key)
            if _done(it, mkt, td) and not (ptd and _done(it, mkt, ptd)):
                due.append((e, it))
    rows = _as_list(s.get("yesterday_results")) + _as_list(s.get("surprise"))
    for e, it in due:
        if not _reported(it, rows, td):
            out.append((True, "어제 일정 결과 없음: {} {} ({} {} 일정) → yesterday_results에 실제·예상 또는 '{}'".format(
                _md(it.get("date")), it.get("event"), "미국" if e.get("market") == "us" else "국내",
                _md(e.get("date")), UNCONFIRMED_RESULT)))
    for r in _as_list(s.get("yesterday_results")):
        if not isinstance(r, dict):
            continue
        if _blank(r.get("actual")) and str(r.get("verdict") or "").strip() not in (UNCONFIRMED_RESULT, "연기", "취소"):
            out.append((True, "어제 일정 결과 실제치 빔: {} → 값 또는 '{}'".format(r.get("event"), UNCONFIRMED_RESULT)))
        elif not _blank(r.get("actual")) and not str(r.get("source") or "").strip():
            out.append((True, "어제 일정 결과 출처 없음: {}".format(r.get("event"))))
    for r in _as_list(s.get("surprise")):
        if isinstance(r, dict) and not _blank(r.get("actual")) and str(r.get("actual")).strip() != "발표 전" \
                and not str(r.get("source") or "").strip():
            out.append((True, "예상 대비 결과 출처 없음: {}".format(r.get("item"))))

    # 4) 직전 회차 일정 중 아직 안 온 항목이 오늘 일정에서 빠짐 (글자 맞춤 → 승격 안 함)
    if prev:
        for it in prev.get("calendar") or []:
            if not _done(it, mkt, td) and not _listed_today(it, s, td):
                out.append((False, "일정 누락: {} {} (직전 회차 {} 일정) → 오늘 일정에 없음, 발표 기관 일정으로 다시 확인".format(
                    _md(it.get("date")), it.get("event"), _md(prev.get("date")))))

    # 5) 반대편 메일 재료 인계 (승격 안 함)
    if cross and td and not s.get("carry_in"):
        others = [e for e in cross.get("entries", []) if e.get("market") not in (None, mkt) and _entry_date(e)
                  and (_entry_date(e) <= td if mkt == "us" else _entry_date(e) < td)
                  and (td - _entry_date(e)).days <= 4 and e.get("key_catalysts")]
        if others:
            o = max(others, key=_entry_date)
            out.append((False, "인계 재료 미기재: {} {} 메일 핵심 재료 '{}' → carry_in에 오늘 상태를 쓸 것".format(
                "미국" if o.get("market") == "us" else "국내", _md(o.get("date")), _cut(o["key_catalysts"][0], 40))))
    return out


def flow_calc(s, led):
    """국내 수급 산술(집중도·받아낸 주체·연속 회차). flow_insight 슬롯이 있을 때만 문장을 만든다.

    반환: (문장 또는 "", notes, findings)
    """
    if s.get("market") != "kr" or "flow_insight" not in s:
        return "", [], []
    fi = s.get("flow_insight") if isinstance(s.get("flow_insight"), dict) else {}
    vals = {}
    for lab in FLOW_LABELS:
        t = _find(s.get("tiles"), lab)
        if t and t.get("chg") is not None and not is_blank(t):
            vals[lab] = float(t["chg"])
    f = vals.get("외국인")
    if not f:
        return "", ["수급 산술 건너뜀: 외국인 금액 없음"], []
    side = "순매도" if f < 0 else "순매수"
    parts, notes, finds = [], [], []
    conc = fi.get("concentration") if isinstance(fi.get("concentration"), dict) else None
    if conc and conc.get("foreign") is not None and float(conc["foreign"]) * f > 0:
        share = float(conc["foreign"]) / f * 100
        parts.append("외국인 코스피 {} {:,.0f}억원 중 {:.1f}%가 {}({:+,.0f}억원)".format(
            side, abs(f), share, conc.get("sector", "?"), float(conc["foreign"])))
    opp = [(k, v) for k, v in vals.items() if k != "외국인" and v * f < 0]
    if opp:
        k, v = max(opp, key=lambda x: abs(x[1]))
        parts.append("반대편 {} {:+,.0f}억원(외국인 {}의 {:.1f}%)".format(k, v, side, abs(v) / abs(f) * 100))
    kq = fi.get("kosdaq") if isinstance(fi.get("kosdaq"), dict) else {}
    kq = {k: float(v) for k, v in kq.items() if k in FLOW_LABELS and v is not None}
    if kq:
        sells = [k for k in FLOW_LABELS if kq.get(k, 0) < 0]
        buys = [k for k in FLOW_LABELS if kq.get(k, 0) > 0]
        grp = sells if len(sells) >= 2 else buys if len(buys) >= 2 else []
        if grp:
            parts.append("코스닥은 {}이 함께 {}({})".format(
                "·".join(grp), "순매도" if grp is sells else "순매수",
                ", ".join("{} {:+,.0f}억원".format(k, kq[k]) for k in grp)))
    # 연속 회차·누적: 장부의 국내 회차 flows로 센다
    td, streak, cum, stop = _target_date(s), 1, f, "장부 끝"
    if led and td:
        hist = sorted([e for e in led.get("entries", []) if e.get("market") == "kr"
                       and _entry_date(e) and _entry_date(e) < td], key=_entry_date, reverse=True)
        for e in hist:
            pf = (e.get("flows") or {}).get("외국인")
            if pf is None:
                stop = "장부 기록 없음"
                break
            if pf * f <= 0:
                stop = "방향 전환"
                break
            streak, cum = streak + 1, cum + float(pf)
        if streak >= 2:
            parts.append("외국인 {}회차 연속 코스피 {}(누적 {:+,.0f}억원{})".format(
                streak, side, cum, ", 장부 기준" if stop != "방향 전환" else ""))
        elif stop == "방향 전환":
            parts.append("외국인 코스피 {} 전환(직전 회차와 반대)".format(side))
        text = "\n".join(_prose_parts(s) + [str(s.get("flow_footnote", ""))])
        for m in re.finditer(r"외국인[^\n。]{0,40}?(\d+)\s*회차\s*연속", text):
            if int(m.group(1)) != streak:
                finds.append((False, "본문 외국인 {}회차 연속이 장부 계산 {}회차와 다름".format(m.group(1), streak)))
    if not parts:
        return "", notes, finds
    line = "수급 산술: " + " · ".join(parts)
    notes.append(line + " (본문에는 이 값을 옮겨 쓴다)")
    return line, notes, finds


def content_ctx(s, flow_line):
    """새 블록 템플릿 컨텍스트. 슬롯이 없으면 IF_* 가 모두 False다."""
    ctx = {}
    yr = [r for r in _as_list(s.get("yesterday_results")) if isinstance(r, dict)]
    spec = {"head": [["항목", "left"], ["실제", "right"], ["예상", "right"], ["직전", "right"],
                     ["판정", "left"], ["출처", "left"]],
            "rows": [[(("{} ".format(_md(r["sched_date"])) if r.get("sched_date") and not str(r.get("event", "")).startswith(_md(r["sched_date"])) else "") + str(r.get("event", ""))),
                      {"t": None} if _blank(r.get("actual")) else str(r["actual"]),
                      "미확인" if _blank(r.get("expected")) else str(r["expected"]),
                      "-" if _blank(r.get("prior")) else str(r["prior"]),
                      r.get("_verdict") or r.get("verdict") or "",
                      str(r.get("source") or "")] for r in yr]}
    ctx["YR_HEAD"], ctx["YR_ROWS"] = table(spec)
    ctx["IF_YR"] = bool(yr)

    sp = [r for r in _as_list(s.get("surprise")) if isinstance(r, dict)]
    spec = {"head": [["항목", "left"], ["실제", "right"], ["예상", "right"], ["직전", "right"],
                     ["판정", "left"], ["출처", "left"]],
            "rows": [[str(r.get("item", "")),
                      {"t": None} if _blank(r.get("actual")) else str(r["actual"]),
                      "미확인" if _blank(r.get("expected")) else str(r["expected"]),
                      "-" if _blank(r.get("prior")) else str(r["prior"]),
                      r.get("_verdict") or r.get("verdict") or "",
                      str(r.get("source") or "")] for r in sp]}
    ctx["SURP_HEAD"], ctx["SURP_ROWS"] = table(spec)
    ctx["IF_SURP"] = bool(sp)
    ctx["SURP_FOOTNOTE"] = s.get("surprise_footnote") or (
        "판정은 실제÷예상으로 계산: EPS ±2%, 매출 ±0.5%, %단위 지표 ±0.1%p 안이면 부합. 예상이 없으면 판정 불가.")

    cats = [c for c in _as_list(s.get("catalysts")) if isinstance(c, dict)]
    spec = {"head": [["대상", "left"], ["등락", "right"], ["원인 · 출처", "left"]],
            "rows": [[str(c.get("target", "")),
                      {"chg": float(c["chg"])} if c.get("chg") is not None else "",
                      cause_text(c)] for c in cats]}
    ctx["CAUSE_HEAD"], ctx["CAUSE_ROWS"] = table(spec)
    ctx["IF_CAUSES"] = bool(cats)

    ci = [carry_text(c) for c in _as_list(s.get("carry_in")) if isinstance(c, dict) and (c.get("item") or c.get("status_now"))]
    ctx["CARRY"] = [{"TEXT": t} for t in ci]
    ctx["IF_CARRY"] = bool(ci)

    ctx["FLOW_CALC"], ctx["IF_FLOW_CALC"] = flow_line, bool(flow_line)
    return ctx


def cause_text(c):
    if _is_unconfirmed(c):
        out = UNCONFIRMED_CAUSE
        if c.get("sector_cause"):
            out += " · 업종 공통 재료({})".format(c["sector_cause"])
        return out
    out = str(c.get("cause") or MISSING)
    if c.get("source"):
        out += " ({})".format(c["source"])
    return out


def carry_text(c):
    frm = str(c.get("from") or "")
    m = re.match(r"(us|kr)\s+(\d{4}-\d{2}-\d{2})", frm)
    if m:
        frm = "{} {}".format("미국" if m.group(1) == "us" else "국내", _md(m.group(2)))
    out = "인계 재료{}: {}".format("({})".format(frm) if frm else "", c.get("item") or "")
    if c.get("status_now"):
        out += " → 지금: {}".format(c["status_now"])
    return out


def split_content(findings):
    """CONTENT_GATE에 따라 (blocks, warns)로 나눈다."""
    blocks, warns = [], []
    for esc, msg in findings:
        line = "[내용] " + msg
        (blocks if (CONTENT_GATE == "block" and esc) else warns).append(line)
    return list(dict.fromkeys(blocks)), list(dict.fromkeys(warns))


SECTOR_MARKETS = (("코스피", "코스피 업종"), ("코스닥", "코스닥 업종"))


def sector_groups(items, market):
    """국내장 업종은 시장별로 나눈다. 이름 앞 '코스피 '/'코스닥 ' 또는 mkt 필드로 구분."""
    if market != "kr":
        return [{"GROUP": "", "IF_GROUP": False, "SECTORS": bars(items, market)}]
    groups = {k: [] for k, _ in SECTOR_MARKETS}
    rest = []
    for it in items:
        name, mk = str(it.get("name", "")), it.get("mkt")
        for k, _ in SECTOR_MARKETS:
            if mk == k or name.startswith(k + " "):
                groups[k].append(dict(it, name=name[len(k) + 1:] if name.startswith(k + " ") else name))
                break
        else:
            rest.append(it)
    if not any(groups.values()):
        return [{"GROUP": "", "IF_GROUP": False, "SECTORS": bars(items, market)}]
    # 막대 길이는 두 시장 공통 눈금으로 그린다
    vals = [abs(x["chg"]) for x in items if x.get("chg") is not None]
    top = max(vals) if vals else 0.0
    out = []
    for k, head in SECTOR_MARKETS:
        if groups[k]:
            out.append({"GROUP": head, "IF_GROUP": True, "SECTORS": bars(groups[k], market, top=top)})
    if rest:
        out.append({"GROUP": "기타", "IF_GROUP": True, "SECTORS": bars(rest, market, top=top)})
    return out


def clean_footer(footer):
    """독자용 푸터에서 MISSING·GATE 같은 내부 문구를 뺀다(게이트 결과는 표준출력에만)."""
    parts = [p.strip() for p in re.split(r"\s·\s", footer or "")]
    keep = [p for p in parts if p and "MISSING" not in p and "GATE" not in p and "{MISSING}" not in p]
    return " · ".join(keep)


# ── slots.json -> 템플릿 컨텍스트 ─────────────────────────────────────────
PARA_SLOTS = [
    ("SUMMARY_PROSE", "10px", "font-size:14.5px; line-height:1.75; text-align:justify;"),
    ("SECTOR_NOTE", "22px", "font-size:13.5px; line-height:1.7; color:#3d3b37;"),
    ("CONS_NOTE", "22px", "font-size:13.5px; line-height:1.7; color:#3d3b37;"),
    ("DEEP_PROSE", "10px", "font-size:14px; line-height:1.75; text-align:justify;"),
]


def build(s, led=None, cross=None):
    market = s.get("market", "us")
    ctx = dict(BANDS.get(market, BANDS["us"]))

    notes = []
    n = sync_us10y(s)                       # A-3: 10년물 한 슬롯
    if n:
        notes.append(n)
    l_notes, l_blocks, l_warns = apply_ledger(s, led, cross)   # 장부: 회차·전일 대비
    notes += l_notes
    notes += normalize_deep_rows(s)         # 공부섹터 라벨: 근거 / 트리거 / 포인트
    dropped = drop_upside_less_rows(s)      # C-1: 현재가 없는 컨센서스 행 제외
    if dropped:
        notes.append("컨센서스 행 제외(현재가 미확보): {}".format(", ".join(dropped)))
    notes += prepare_content(s)             # B안: 판정 계산, 지난 트리거 행
    notes += apply_flow_basis(s, led, cross)   # 가안: 수급 잠정·확정 표기와 각주

    ctx.update({
        "REPORT_KIND": "미국장" if market == "us" else "국내장",
        "DATE_LABEL": s.get("date_label", ""),
        "ISSUE_NO": s.get("issue_no", ""),
        "IF_ISSUE_NO": bool(s.get("issue_no")),
        "HEADLINE": s.get("headline", ""),
        "SUBTITLE": s.get("subtitle", ""),
        "SUMMARY_PROSE": s.get("summary_prose", ""),
        "SECTION2_TITLE": s.get("section2_title", "섹터 · 종목"),
        "SECTION4_TITLE": s.get("section4_title", ""),
        "SECTOR_NOTE": s.get("sector_note", ""),
        "SECTOR_FOOTNOTE": s.get("sector_footnote", ""),
        "SECTOR_NOTE_TOP": s.get("sector_note_top", ""),
        "IF_SECTOR_NOTE_TOP": bool(s.get("sector_note_top")),
        "CONS_NOTE": s.get("cons_note", ""),
        "CONS_FOOTNOTE": s.get("cons_footnote", ""),
        "MAP_HEAD_1": s.get("map_head_1", ""),
        "MAP_HEAD_2": s.get("map_head_2", ""),
        "S4_FOOTNOTE": s.get("s4_footnote", ""),
        "FLOW_FOOTNOTE": s.get("flow_footnote", ""),
        "S5_FOOTNOTE": s.get("s5_footnote", ""),
        "SOURCE_NOTE_1": s.get("source_note_1", ""),
    })

    tiles = tiles_of(s.get("tiles"), per_row=4)
    ctx["TILES_ROW1"], ctx["TILES_ROW2"] = tiles[:4], tiles[4:8]

    aux = tiles_of(s.get("aux"))
    ctx["AUX"], ctx["IF_AUX"] = aux, bool(aux)

    ctx["KEY_POINTS"] = [{"N": str(i + 1), "TEXT": t}
                         for i, t in enumerate(s.get("key_points") or [])]

    ctx["SECTOR_GROUPS"] = sector_groups(s.get("sectors") or [], market)

    mh, mr = table(s.get("movers") or {})
    ctx["MOVERS_HEAD"], ctx["MOVERS_ROWS"] = mh, mr

    rt = tiles_of(s.get("rate_tiles"))
    ctx["RATE_TILES"], ctx["IF_RATE_TILES"] = rt, bool(rt)

    ctx["MACRO_ROWS"] = [{"K": r.get("k", ""), "V": r.get("v", "")}
                         for r in (s.get("macro_rows") or [])]

    ch, cr = table(s.get("consensus") or {})
    ctx["CONS_HEAD"], ctx["CONS_ROWS"] = ch, cr
    ctx["IF_CONS"] = bool(cr)

    s4 = tiles_of(s.get("s4_tiles"))
    ctx["S4_TILES"], ctx["IF_S4_TILES"] = s4, bool(s4)

    fh, fr = table(s.get("flow") or {})
    ctx["FLOW_HEAD"], ctx["FLOW_ROWS"] = fh, fr
    ctx["IF_S4_FLOW"] = bool(fr)

    ctx["MAP_ROWS"] = [{
        "A": r.get("a", ""), "B": r.get("b", ""),
        "DIR": r.get("dir", "중립"),
        "DIR_COLOR": DIR_COLORS.get(r.get("dir", "중립"), MUTED),
    } for r in (s.get("map_rows") or [])]

    ctx["CAL_GROUPS"] = [{
        "GROUP": g.get("group", ""),
        "PAD_TOP": 0 if i == 0 else 10,
        "ROWS": [{"D": r.get("d", ""), "T": r.get("t", "")} for r in (g.get("rows") or [])],
    } for i, g in enumerate(s.get("calendar_groups") or [])]

    ctx["NEWS"] = [{"TITLE": n.get("title", ""), "URL": n.get("url", ""),
                    "DATE": n.get("date", "")} for n in (s.get("news") or [])]

    dd = s.get("deep_dive") or {}
    ctx["DEEP_TITLE"] = dd.get("title", "")
    ctx["DEEP_PROSE"] = dd.get("prose", "")
    ctx["DEEP_ROWS"] = [{"K": r.get("k", ""), "V": r.get("v", "")} for r in (dd.get("rows") or [])]

    flow_line, f_notes, f_finds = flow_calc(s, led)        # B안: 국내 수급 산술
    notes += f_notes
    ctx.update(content_ctx(s, flow_line))

    status, blocks, warns = gate(s)
    c_blocks, c_warns = split_content(content_checks(s, led, cross) + f_finds)   # B안: [내용] 검사
    blocks = l_blocks + blocks + c_blocks
    warns = l_warns + warns + flow_checks(s) + c_warns
    status = "PASS" if not blocks else "HOLD"
    ctx["IF_MISSING"] = count_missing(s) > 0
    ctx["FOOTER_STATUS"] = clean_footer(s.get("footer_status", ""))   # 게이트 결과는 표준출력에만
    for k, m, st in PARA_SLOTS:               # 문단판: 긴 본문 문단 나누기
        ctx["RAW_{}_PARAS".format(k)] = para_html(ctx.get(k, ""), st, m)
    return ctx, status, blocks, warns, notes


# ── 평문(plain) ───────────────────────────────────────────────────────────
def plain(s, ctx):
    L = []
    add = L.append
    add("[{} 마감] {}".format(ctx["REPORT_KIND"], s.get("headline", "")))
    add(s.get("date_label", "") + (" · No.{}".format(s["issue_no"]) if s.get("issue_no") else ""))
    add(s.get("subtitle", ""))
    add("")
    add("── 지수 ──")
    for t in (s.get("tiles") or []):
        d = tile(t)
        add("{}  {}  {}".format(d["LABEL"], d["VALUE"], d["CHG"]).rstrip())
    add("")
    add("── 1. 마감 요약 ──")
    for i, k in enumerate(s.get("key_points") or []):
        add("{}. {}".format(i + 1, k))
    if ctx.get("IF_YR"):                     # B안: 어제 일정 결과
        add("")
        add("[어제 일정 결과]")
        for r in ctx["YR_ROWS"]:
            add(plain_result_row(r))
    add("")
    add(plain_paras(s.get("summary_prose", "")))
    for c in ctx.get("CARRY") or []:          # B안: 인계 재료
        add(c["TEXT"])
    if s.get("aux"):
        add("")
        parts = []
        for a in s["aux"]:
            d = tile(a)
            parts.append("{} {} {}".format(d["LABEL"], d["VALUE"], d["CHG"]).rstrip())
        add(" / ".join(parts))
    add("")
    add("── 2. {} ──".format(s.get("section2_title", "")))
    for g in sector_groups(s.get("sectors") or [], s.get("market", "us")):
        if g["GROUP"]:
            add("[{}]".format(g["GROUP"]))
        for x in g["SECTORS"]:
            add("{}  {} {}".format(x["NAME"], x["CHG"], x["RAW"]).rstrip())
    if ctx.get("IF_CAUSES"):                 # B안: 큰 등락 원인
        add("")
        add("[큰 등락 원인]")
        for r in ctx["CAUSE_ROWS"]:
            c = [x["TEXT"] for x in r["CELLS"]]
            add("{} {}: {}".format(c[0], c[1], c[2]).replace("  ", " "))
    if s.get("sector_note"):
        add("")
        add(plain_paras(s["sector_note"]))
    add("")
    add("── 3. 매크로 · 컨센서스 ──")
    for r in (s.get("macro_rows") or []):
        add("{}: {}".format(r.get("k", ""), r.get("v", "")))
    if ctx.get("IF_SURP"):                   # B안: 예상 대비 결과
        add("")
        add("[예상 대비 결과]")
        for r in ctx["SURP_ROWS"]:
            add(plain_result_row(r))
    if s.get("cons_note"):
        add("")
        add(plain_paras(s["cons_note"]))
    add("")
    add("── 4. {} ──".format(s.get("section4_title", "")))
    if ctx.get("IF_FLOW_CALC"):              # B안: 수급 산술
        add(ctx["FLOW_CALC"])
    for r in (s.get("map_rows") or []):
        add("{} → {} [{}]".format(r.get("a", ""), r.get("b", ""), r.get("dir", "중립")))
    add("")
    add("── 5. 일정 · 뉴스 ──")
    for g in (s.get("calendar_groups") or []):
        add("[{}]".format(g.get("group", "")))
        for r in (g.get("rows") or []):
            add("{} — {}".format(r.get("d", ""), r.get("t", "")))
    for n in (s.get("news") or []):
        add("{} ({}) {}".format(n.get("title", ""), n.get("date", ""), n.get("url", "")))
    dd = s.get("deep_dive") or {}
    add("")
    add("── 6. 공부섹터 — {} ──".format(dd.get("title", "")))
    add(plain_paras(dd.get("prose", "")))
    for r in (dd.get("rows") or []):
        add("{}: {}".format(r.get("k", ""), r.get("v", "")))
    add("")
    if ctx["FOOTER_STATUS"]:
        add(ctx["FOOTER_STATUS"])
    add("투자 판단의 참고 자료이며 투자 권유가 아닙니다.")
    return "\n".join(L)


def plain_result_row(r):
    c = [x["TEXT"] for x in r["CELLS"]]
    out = "- {}: 실제 {} · 예상 {} · 직전 {}".format(c[0], c[1], c[2], c[3])
    if c[4]:
        out += " · {}".format(c[4])
    if c[5]:
        out += " ({})".format(c[5])
    return out


TEMPLATE = r"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{REPORT_KIND}} 마감 리포트 — {{DATE_LABEL}}</title>
</head>
<!--
  마감 리포트 공용 템플릿 (미국장·국내장)
  - 슬롯: {{NAME}}  /  반복: {{#ROWS}} … {{/ROWS}}  /  조건: {{#IF_X}} … {{/IF_X}}

  ★메일 클라이언트 제약 (2026-09-22 실측, Gmail 초안 저장 시점에 적용)
    1. CSS `background` 단축 속성은 통째로 삭제된다. 반드시 bgcolor 속성 +
       style="background-color:…" 두 벌로 선언한다. `background:`를 다시 쓰지 말 것.
    2. <!doctype>/<html>/<head>/<body>와 role 속성은 삭제된다.
       => 페이지 배경을 <body>에 걸면 사라진다. 최외곽 <table>/<td>에 건다.
    3. 웹폰트는 로드되지 않는다. 'JetBrains Mono' 등 monospace 지정은 타자기체로
       폴백돼 보기 나쁘다. 시스템 고딕만 쓴다.
    4. 막대는 <div> 배경이 아니라 <td bgcolor>로 그린다.

  - 색은 mkreport.py가 등락 부호로 결정: UP=#C8102E DOWN=#1D5BB0 FLAT(±0.05%)=#1E8449 NA=#8a877f
  - 막대 폭 {{BAR_PX}} = max(1, round(|chg| / max|chg| * 118)), 여백 {{PAD_PX}} = 118 − BAR_PX.
  - 값이 null이면 "[미확보]"가 회색으로 들어가고 등락 칸은 빈 칸이다. 근사치 대체 금지.
-->
<body style="margin:0; padding:0;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#f0efec" style="background-color:#f0efec;">
<tr><td align="center" bgcolor="#f0efec" style="background-color:#f0efec; padding:16px 8px;">
<table role="presentation" width="640" cellpadding="0" cellspacing="0" bgcolor="#ffffff" style="width:640px; max-width:100%; background-color:#ffffff; color:#1a1a1a; font-family:'Noto Sans KR','Apple SD Gothic Neo','Malgun Gothic',sans-serif; font-size:14px; line-height:1.6;">

<!-- ===== 밴드 ===== -->
<tr><td bgcolor="{{BAND}}" style="background-color:{{BAND}}; color:#ffffff; padding:20px 40px 22px 40px;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
    <tr>
      <td style="font-size:11.5px; letter-spacing:0.08em; color:#c7d3dc;">DAILY MARKET WRAP · {{MARKET_TAG}}</td>
      <td align="right" style="font-size:11.5px; letter-spacing:0.08em; color:#c7d3dc;">{{DATE_LABEL}}{{#IF_ISSUE_NO}} · No.{{ISSUE_NO}}{{/IF_ISSUE_NO}}</td>
    </tr>
    <tr><td colspan="2" style="padding-top:10px; font-size:24px; font-weight:900; line-height:1.35; letter-spacing:-0.01em; color:#ffffff;">{{HEADLINE}}</td></tr>
    <tr><td colspan="2" style="padding-top:8px; font-size:13px; color:#dbe4ea;">{{SUBTITLE}}</td></tr>
  </table>
</td></tr>

<!-- ===== 지수 타일 (8칸, 4×2) ===== -->
<tr><td bgcolor="{{BAND_TINT}}" style="background-color:{{BAND_TINT}}; border-bottom:1px solid #d5dbe2; padding:14px 40px;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="table-layout:fixed;">
    <tr>
    {{#TILES_ROW1}}
      <td width="{{W}}%" style="padding:4px;">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#ffffff" style="background-color:#ffffff; border:1px solid #d5dbe2;">
          <tr><td style="padding:8px 10px;">
            <div style="font-size:11px; color:#6b6963;">{{LABEL}}</div>
            <div style="font-size:17px; font-weight:700; color:{{VALUE_COLOR}};">{{VALUE}}</div>
            <div style="font-size:12.5px; color:{{COLOR}};">{{CHG}}&nbsp;</div>
          </td></tr>
        </table>
      </td>
    {{/TILES_ROW1}}
    </tr>
    <tr>
    {{#TILES_ROW2}}
      <td width="{{W}}%" style="padding:4px;">
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#ffffff" style="background-color:#ffffff; border:1px solid #d5dbe2;">
          <tr><td style="padding:8px 10px;">
            <div style="font-size:11px; color:#6b6963;">{{LABEL}}</div>
            <div style="font-size:17px; font-weight:700; color:{{VALUE_COLOR}};">{{VALUE}}</div>
            <div style="font-size:12.5px; color:{{COLOR}};">{{CHG}}&nbsp;</div>
          </td></tr>
        </table>
      </td>
    {{/TILES_ROW2}}
    </tr>
  </table>
</td></tr>

<tr><td style="padding:22px 40px 26px 40px;">

<!-- ===== 1. 마감 요약 ===== -->
<div style="font-size:15.5px; font-weight:700; color:{{BAND}}; border-bottom:2px solid {{BAND}}; padding-bottom:4px; margin-bottom:10px;">1. 마감 요약</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border:1px solid {{BAND}}; margin-bottom:10px;">
  <tr><td style="padding:12px 16px; font-size:13.5px;">
    {{#KEY_POINTS}}
    <table role="presentation" cellpadding="0" cellspacing="0"><tr>
      <td valign="top" style="font-weight:700; color:{{BAND}}; width:16px; padding:2px 0;">{{N}}</td>
      <td style="padding:2px 0;">{{TEXT}}</td>
    </tr></table>
    {{/KEY_POINTS}}
  </td></tr>
</table>{{#IF_YR}}
<div style="font-size:12.5px; font-weight:700; color:{{BAND}}; margin:6px 0 2px;">어제 일정 결과</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse; font-size:12.5px; margin-bottom:10px;">
  <tr bgcolor="{{BAND_TINT}}" style="background-color:{{BAND_TINT}};">
    {{#YR_HEAD}}<th align="{{ALIGN}}" bgcolor="{{BAND_TINT}}" style="background-color:{{BAND_TINT}}; padding:6px 8px; color:{{BAND}}; font-weight:700;">{{TEXT}}</th>{{/YR_HEAD}}
  </tr>
  {{#YR_ROWS}}
  <tr>
    {{#CELLS}}<td align="{{ALIGN}}" style="padding:4px 8px; color:{{COLOR}}; border-bottom:1px solid #e3e6ea;">{{TEXT}}</td>{{/CELLS}}
  </tr>
  {{/YR_ROWS}}
</table>{{/IF_YR}}
{{RAW_SUMMARY_PROSE_PARAS}}{{#IF_CARRY}}
{{#CARRY}}<div style="font-size:11.5px; color:#6b6963; margin-bottom:6px;">{{TEXT}}</div>{{/CARRY}}{{/IF_CARRY}}
{{#IF_AUX}}
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="table-layout:fixed; border-top:1px solid #d5dbe2; border-bottom:1px solid #d5dbe2; font-size:12.5px; margin-bottom:6px;">
  <tr>
  {{#AUX}}
    <td width="{{W}}%" style="padding:6px 4px;"><span style="color:#6b6963;">{{LABEL}}</span> &nbsp;<span style="color:{{VALUE_COLOR}};">{{VALUE}}</span> <span style="color:{{COLOR}};">{{CHG}}</span></td>
  {{/AUX}}
  </tr>
</table>
{{/IF_AUX}}
<div style="font-size:11.5px; color:#6b6963; margin-bottom:22px;">{{SOURCE_NOTE_1}} <span style="color:#C8102E;">상승</span> <span style="color:#1D5BB0;">하락</span> <span style="color:#1E8449;">보합(±0.05%)</span>. [미확보]는 수집 실패 항목, 근사치로 대체하지 않음.</div>

<!-- ===== 2. 섹터·종목 ===== -->
<div style="font-size:15.5px; font-weight:700; color:{{BAND}}; border-bottom:2px solid {{BAND}}; padding-bottom:4px; margin-bottom:10px;">2. {{SECTION2_TITLE}}</div>
{{#IF_SECTOR_NOTE_TOP}}<div style="font-size:12px; color:#6b6963; margin-bottom:4px;">{{SECTOR_NOTE_TOP}}</div>{{/IF_SECTOR_NOTE_TOP}}
{{#SECTOR_GROUPS}}
{{#IF_GROUP}}<div style="font-size:12.5px; font-weight:700; color:{{BAND}}; margin:6px 0 2px;">{{GROUP}}</div>{{/IF_GROUP}}
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="font-size:13px; margin-bottom:6px;">
  {{#SECTORS}}
  <tr>
    <td width="120" align="right" style="padding:2px 8px 2px 0;">{{NAME}}</td>
    <td width="118" style="padding:2px 0;">{{#IF_NEG}}<table role="presentation" width="118" cellpadding="0" cellspacing="0" style="border-collapse:collapse;"><tr>{{#IF_PAD}}<td width="{{PAD_PX}}" style="font-size:0; line-height:0;">&nbsp;</td>{{/IF_PAD}}<td bgcolor="{{COLOR}}" width="{{BAR_PX}}" height="11" style="background-color:{{COLOR}}; font-size:0; line-height:0;">&nbsp;</td></tr></table>{{/IF_NEG}}</td>
    <td width="1" bgcolor="{{BAND}}" height="13" style="background-color:{{BAND}}; padding:0; font-size:0; line-height:0;">&nbsp;</td>
    <td width="118" style="padding:2px 0;">{{#IF_POS}}<table role="presentation" width="118" cellpadding="0" cellspacing="0" style="border-collapse:collapse;"><tr><td bgcolor="{{COLOR}}" width="{{BAR_PX}}" height="11" style="background-color:{{COLOR}}; font-size:0; line-height:0;">&nbsp;</td>{{#IF_PAD}}<td width="{{PAD_PX}}" style="font-size:0; line-height:0;">&nbsp;</td>{{/IF_PAD}}</tr></table>{{/IF_POS}}</td>
    <td align="right" style="padding:2px 0 2px 8px; color:{{COLOR}};">{{CHG}}{{#RAW}} <span style="color:#8a877f; font-size:11.5px;">{{RAW}}</span>{{/RAW}}</td>
  </tr>
  {{/SECTORS}}
</table>
{{/SECTOR_GROUPS}}
<div style="font-size:11.5px; color:#6b6963; border-top:1px solid #d5dbe2; padding-top:4px; margin-bottom:10px;">{{SECTOR_FOOTNOTE}}</div>

<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse; font-size:13.5px; margin-bottom:10px;">
  <tr bgcolor="{{BAND_TINT}}" style="background-color:{{BAND_TINT}};">
    {{#MOVERS_HEAD}}<th align="{{ALIGN}}" bgcolor="{{BAND_TINT}}" style="background-color:{{BAND_TINT}}; padding:6px 8px; color:{{BAND}}; font-weight:700;">{{TEXT}}</th>{{/MOVERS_HEAD}}
  </tr>
  {{#MOVERS_ROWS}}
  <tr>
    {{#CELLS}}<td align="{{ALIGN}}" style="padding:4px 8px; color:{{COLOR}}; border-bottom:1px solid #e3e6ea;">{{TEXT}}</td>{{/CELLS}}
  </tr>
  {{/MOVERS_ROWS}}
</table>
{{#IF_CAUSES}}<div style="font-size:12.5px; font-weight:700; color:{{BAND}}; margin:6px 0 2px;">큰 등락 원인</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse; font-size:13.5px; margin-bottom:10px;">
  <tr bgcolor="{{BAND_TINT}}" style="background-color:{{BAND_TINT}};">
    {{#CAUSE_HEAD}}<th align="{{ALIGN}}" bgcolor="{{BAND_TINT}}" style="background-color:{{BAND_TINT}}; padding:6px 8px; color:{{BAND}}; font-weight:700;">{{TEXT}}</th>{{/CAUSE_HEAD}}
  </tr>
  {{#CAUSE_ROWS}}
  <tr>
    {{#CELLS}}<td align="{{ALIGN}}" style="padding:4px 8px; color:{{COLOR}}; border-bottom:1px solid #e3e6ea;">{{TEXT}}</td>{{/CELLS}}
  </tr>
  {{/CAUSE_ROWS}}
</table>
{{/IF_CAUSES}}{{RAW_SECTOR_NOTE_PARAS}}

<!-- ===== 3. 매크로·컨센서스 ===== -->
<div style="font-size:15.5px; font-weight:700; color:{{BAND}}; border-bottom:2px solid {{BAND}}; padding-bottom:4px; margin-bottom:10px;">3. 매크로 · 컨센서스</div>
{{#IF_RATE_TILES}}
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="table-layout:fixed; margin-bottom:10px;">
  <tr>
  {{#RATE_TILES}}
    <td width="{{W}}%" style="padding:4px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#ffffff" style="background-color:#ffffff; border:1px solid #d5dbe2;"><tr><td style="padding:8px 10px;">
        <div style="font-size:11px; color:#6b6963;">{{LABEL}}</div>
        <div style="font-size:19px; font-weight:700; color:{{VALUE_COLOR}};">{{VALUE}}</div>
        <div style="font-size:12.5px; color:{{COLOR}};">{{CHG}}&nbsp;</div>
      </td></tr></table>
    </td>
  {{/RATE_TILES}}
  </tr>
</table>
{{/IF_RATE_TILES}}
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse; font-size:13.5px; margin-bottom:10px;">
  {{#MACRO_ROWS}}
  <tr>
    <td width="100" bgcolor="{{BAND_TINT}}" style="background-color:{{BAND_TINT}}; padding:5px 8px; font-weight:700; color:{{BAND}}; border-bottom:1px solid #e3e6ea;">{{K}}</td>
    <td style="padding:5px 8px; border-bottom:1px solid #e3e6ea;">{{V}}</td>
  </tr>
  {{/MACRO_ROWS}}
</table>
{{#IF_SURP}}<div style="font-size:12.5px; font-weight:700; color:{{BAND}}; margin:6px 0 2px;">예상 대비 결과</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse; font-size:12.5px; margin-bottom:6px;">
  <tr bgcolor="{{BAND_TINT}}" style="background-color:{{BAND_TINT}};">
    {{#SURP_HEAD}}<th align="{{ALIGN}}" bgcolor="{{BAND_TINT}}" style="background-color:{{BAND_TINT}}; padding:6px 8px; color:{{BAND}}; font-weight:700;">{{TEXT}}</th>{{/SURP_HEAD}}
  </tr>
  {{#SURP_ROWS}}
  <tr>
    {{#CELLS}}<td align="{{ALIGN}}" style="padding:4px 8px; color:{{COLOR}}; border-bottom:1px solid #e3e6ea;">{{TEXT}}</td>{{/CELLS}}
  </tr>
  {{/SURP_ROWS}}
</table>
<div style="font-size:11.5px; color:#6b6963; margin-bottom:10px;">{{SURP_FOOTNOTE}}</div>
{{/IF_SURP}}{{#IF_CONS}}
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse; font-size:12.5px; margin-bottom:6px;">
  <tr bgcolor="{{BAND_TINT}}" style="background-color:{{BAND_TINT}};">
    {{#CONS_HEAD}}<th align="{{ALIGN}}" bgcolor="{{BAND_TINT}}" style="background-color:{{BAND_TINT}}; padding:6px 8px; color:{{BAND}}; font-weight:700;">{{TEXT}}</th>{{/CONS_HEAD}}
  </tr>
  {{#CONS_ROWS}}
  <tr>
    {{#CELLS}}<td align="{{ALIGN}}" style="padding:4px 8px; color:{{COLOR}}; border-bottom:1px solid #e3e6ea;">{{TEXT}}</td>{{/CELLS}}
  </tr>
  {{/CONS_ROWS}}
</table>
<div style="font-size:11.5px; color:#6b6963; margin-bottom:6px;">{{CONS_FOOTNOTE}}</div>
{{/IF_CONS}}
{{RAW_CONS_NOTE_PARAS}}

<!-- ===== 4. 국내 read-through (미국장) / 수급·내일 관전 (국내장) ===== -->
<div style="font-size:15.5px; font-weight:700; color:{{BAND}}; border-bottom:2px solid {{BAND}}; padding-bottom:4px; margin-bottom:10px;">4. {{SECTION4_TITLE}}</div>
{{#IF_S4_TILES}}
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="table-layout:fixed; margin-bottom:10px;">
  <tr>
  {{#S4_TILES}}
    <td width="{{W}}%" style="padding:4px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="#ffffff" style="background-color:#ffffff; border:1px solid #d5dbe2;"><tr><td style="padding:8px 10px;">
        <div style="font-size:11px; color:#6b6963;">{{LABEL}}</div>
        <div style="font-size:17px; font-weight:700; color:{{VALUE_COLOR}};">{{VALUE}}</div>
        <div style="font-size:12.5px; color:{{COLOR}};">{{CHG}}&nbsp;</div>
      </td></tr></table>
    </td>
  {{/S4_TILES}}
  </tr>
</table>
{{/IF_S4_TILES}}
{{#IF_S4_FLOW}}
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse; font-size:13.5px; margin-bottom:6px;">
  <tr bgcolor="{{BAND_TINT}}" style="background-color:{{BAND_TINT}};">
    {{#FLOW_HEAD}}<th align="{{ALIGN}}" bgcolor="{{BAND_TINT}}" style="background-color:{{BAND_TINT}}; padding:6px 8px; color:{{BAND}}; font-weight:700;">{{TEXT}}</th>{{/FLOW_HEAD}}
  </tr>
  {{#FLOW_ROWS}}
  <tr>
    {{#CELLS}}<td align="{{ALIGN}}" style="padding:5px 8px; color:{{COLOR}}; border-bottom:1px solid #e3e6ea;">{{TEXT}}</td>{{/CELLS}}
  </tr>
  {{/FLOW_ROWS}}
</table>
<div style="font-size:11.5px; color:#6b6963; margin-bottom:10px;">{{FLOW_FOOTNOTE}}</div>
{{/IF_S4_FLOW}}{{#IF_FLOW_CALC}}
<p style="margin:0 0 10px 0; font-size:13.5px; line-height:1.7; color:#3d3b37;">{{FLOW_CALC}}</p>{{/IF_FLOW_CALC}}
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse; font-size:13.5px; margin-bottom:6px;">
  <tr bgcolor="{{BAND_TINT}}" style="background-color:{{BAND_TINT}};">
    <th align="left" width="165" bgcolor="{{BAND_TINT}}" style="background-color:{{BAND_TINT}}; padding:6px 8px; color:{{BAND}}; font-weight:700;">{{MAP_HEAD_1}}</th>
    <th align="left" bgcolor="{{BAND_TINT}}" style="background-color:{{BAND_TINT}}; padding:6px 8px; color:{{BAND}}; font-weight:700;">{{MAP_HEAD_2}}</th>
    <th align="left" width="52" bgcolor="{{BAND_TINT}}" style="background-color:{{BAND_TINT}}; padding:6px 8px; color:{{BAND}}; font-weight:700;">방향</th>
  </tr>
  {{#MAP_ROWS}}
  <tr>
    <td style="padding:5px 8px; border-bottom:1px solid #e3e6ea;">{{A}}</td>
    <td style="padding:5px 8px; border-bottom:1px solid #e3e6ea;">{{B}}</td>
    <td style="padding:5px 8px; border-bottom:1px solid #e3e6ea; color:{{DIR_COLOR}}; font-weight:700;">{{DIR}}</td>
  </tr>
  {{/MAP_ROWS}}
</table>
<div style="font-size:11.5px; color:#6b6963; margin-bottom:22px;">{{S4_FOOTNOTE}}</div>

<!-- ===== 5. 일정·뉴스 ===== -->
<div style="font-size:15.5px; font-weight:700; color:{{BAND}}; border-bottom:2px solid {{BAND}}; padding-bottom:4px; margin-bottom:10px;">5. 일정 · 뉴스</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="font-size:13.5px; margin-bottom:6px;">
  <tr>
    <td width="50%" valign="top" style="padding-right:12px;">
      {{#CAL_GROUPS}}
      <div style="font-weight:700; color:{{BAND}}; padding:{{PAD_TOP}}px 8px 4px 8px;">{{GROUP}}</div>
      {{#ROWS}}
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
        <td width="74" valign="top" style="padding:4px 8px; color:{{BAND}}; font-weight:700; border-bottom:1px solid #e3e6ea;">{{D}}</td>
        <td style="padding:4px 8px; border-bottom:1px solid #e3e6ea;">{{T}}</td>
      </tr></table>
      {{/ROWS}}
      {{/CAL_GROUPS}}
    </td>
    <td width="50%" valign="top" style="padding-left:12px;">
      <div style="font-weight:700; color:{{BAND}}; padding:0 8px 4px 8px;">뉴스</div>
      {{#NEWS}}
      <div style="padding:4px 8px; border-bottom:1px solid #e3e6ea;"><a href="{{URL}}" style="color:{{BAND}}; text-decoration:underline;">{{TITLE}}</a> <span style="color:#6b6963;">· {{DATE}}</span></div>
      {{/NEWS}}
    </td>
  </tr>
</table>
<div style="font-size:11.5px; color:#6b6963; margin-bottom:22px;">{{S5_FOOTNOTE}}</div>

<!-- ===== 6. 공부섹터 ===== -->
<div style="font-size:15.5px; font-weight:700; color:{{BAND}}; border-bottom:2px solid {{BAND}}; padding-bottom:4px; margin-bottom:10px;">6. 공부섹터 — {{DEEP_TITLE}}</div>
{{RAW_DEEP_PROSE_PARAS}}
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse; font-size:13.5px; margin-bottom:22px;">
  {{#DEEP_ROWS}}
  <tr>
    <td width="100" bgcolor="{{BAND_TINT}}" style="background-color:{{BAND_TINT}}; padding:5px 8px; font-weight:700; color:{{BAND}}; border-bottom:1px solid #e3e6ea;">{{K}}</td>
    <td style="padding:5px 8px; border-bottom:1px solid #e3e6ea;">{{V}}</td>
  </tr>
  {{/DEEP_ROWS}}
</table>

<!-- ===== 푸터 ===== -->
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-top:1px solid {{BAND}}; font-size:11.5px; color:#6b6963;">
  <tr>
    <td style="padding-top:10px;">{{FOOTER_STATUS}}</td>
    <td align="right" style="padding-top:10px;">투자 판단의 참고 자료이며 투자 권유가 아닙니다.</td>
  </tr>
</table>

</td></tr>
</table>
</td></tr>
</table>
</body>
</html>
"""


def main():
    argv, opts, args, flags = sys.argv[1:], {}, [], set()
    i = 0
    while i < len(argv):                     # --prev 파일, --cross 파일, 그 밖의 --플래그
        a = argv[i]
        if a in ("--prev", "--cross") and i + 1 < len(argv):
            opts[a], i = argv[i + 1], i + 2
            continue
        (flags.add(a) if a.startswith("--") else args.append(a))
        i += 1

    if "--dump-template" in flags:           # template_email.html 재생성용
        sys.stdout.write(TEMPLATE)
        return 0
    if not args:
        sys.stderr.write("usage: mkreport.py slots.json [outdir] [--prev ledger.json] [--cross ledger.json]\n")
        return 2

    with open(args[0], encoding="utf-8-sig") as f:
        slots = json.load(f)
    outdir = args[1] if len(args) > 1 else "."

    led = load_ledger(opts.get("--prev"))
    cross = load_ledger(opts.get("--cross")) if opts.get("--cross") else led   # 한 파일이면 같은 장부
    ctx, status, blocks, warns, notes = build(slots, led, cross)
    body_html = render(TEMPLATE, ctx)
    body_txt = plain(slots, ctx)

    with open(os.path.join(outdir, "body.html"), "w", encoding="utf-8") as f:
        f.write(body_html)
    with open(os.path.join(outdir, "body.txt"), "w", encoding="utf-8") as f:
        f.write(body_txt)

    print("GATE {} · MISSING {}".format(status, count_missing(slots)))
    for n in notes:
        print("NOTE: {}".format(n))
    for b in blocks:
        print("BLOCK: {}".format(b))
    for w in warns:
        print("WARN: {}".format(w))
    leftover = re.findall(r"\{\{[^}]*\}\}", body_html)
    print("LEFTOVER_SLOTS: {}".format(len(leftover)))
    # Gmail이 지우는 `background` 단축 속성이 남아 있으면 안 된다(주석은 제외)
    bad_bg = len(re.findall(r"background\s*:", re.sub(r"<!--.*?-->", "", body_html, flags=re.S)))
    print("LEGACY_BACKGROUND_SHORTHAND: {}".format(bad_bg))
    print("WROTE: {}/body.html {} bytes, {}/body.txt {} bytes".format(
        outdir, len(body_html.encode("utf-8")), outdir, len(body_txt.encode("utf-8"))))
    if slots.get("date"):
        write_ledger(led, slots, os.path.join(outdir, "ledger.json"), warns)
        print("LEDGER: {}/ledger.json No.{} (초안을 만든 뒤에만 장부를 올릴 것)".format(
            outdir, slots.get("issue_no") or "-"))
    if status == "HOLD":
        print("초안을 만들지 말 것. BLOCK 사유를 고쳐 slots.json을 다시 쓰고 재실행한다.")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
