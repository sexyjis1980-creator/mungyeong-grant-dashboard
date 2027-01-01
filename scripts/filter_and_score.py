"""문경큰사람 농촌체험휴양마을 맞춤형 공고 필터링·점수화·중복 제거.

data/raw_notices.json → data/notices.json

적합도 점수(relevance_score, 100점 만점) = 관할 구역(40) + 업종·수요 키워드(40) + 신청 자격(20) - 감점
선별 기준을 바꾸려면 아래 '조정 가능한 기준' 부분만 고치면 된다.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW_PATH = ROOT / "data" / "raw_notices.json"
OUT_PATH = ROOT / "data" / "notices.json"
KST = timezone(timedelta(hours=9))

# =========================================================================== 조정 가능한 기준

MIN_SCORE = 35              # 이 점수 미만은 대시보드에 싣지 않음
KEEP_CLOSED_DAYS = 30       # 마감된 공고를 참고용으로 남겨두는 기간
KEEP_UNDATED_DAYS = 30      # 마감일을 알 수 없는 공고를 게시일로부터 남겨두는 기간
KEEP_UNSEEN_DAYS = 14       # 상시 공고가 출처 목록에서 사라진 뒤 남겨두는 기간
CARRY_HOURS = 36            # 접속에 실패해도 이 시간 안에 다른 쪽(GitHub/마을 PC)이 읽었으면 정상으로 본다
STALE_HOURS = 48            # 이 시간 넘게 수집되지 않은 기관은 실패로 표시한다

REGION_POINTS = {1: 40, 2: 25, 3: 15, 0: 0}
REGION_NAMES = {1: "문경시", 2: "경상북도", 3: "중앙부처·전국", 0: "기타"}

# 카테고리별 (핵심어, 보조어). 핵심어는 우리 마을 수요와 직접 맞는 말, 보조어는 넓은 말.
CATEGORIES: dict[str, tuple[str, str]] = {
    "인건비·운영지원": (
        r"사무장|마을\s*해설사|체험\s*지도사|농촌\s*체험\s*지도|마을\s*활동가|농촌관광\s*(전문)?\s*(인력|교육)"
        r"|체험휴양마을\s*(운영|활성화|역량)|마을\s*기업|마을\s*공동체|마을\s*리더|농촌\s*크리에이터",
        r"인건비|역량\s*강화|컨설팅|운영비|전문\s*인력|교육생|실용교육|해설사|사회적\s*기업"),
    "시설·환경개선": (
        r"숙박\s*시설|농어?촌\s*민박|공동\s*이용\s*시설|공동\s*시설|노후\s*시설|마을\s*경관|경관\s*개선|무장애|열린\s*관광"
        r"|마을\s*만들기|농촌\s*공간|빈집|유휴\s*시설|농촌\s*유학",
        r"개보수|리모델링|시설\s*개선|환경\s*개선|안전\s*설비|안전\s*점검|소방\s*(시설|설비)|위생\s*(시설|설비|등급)|화장실|주거\s*환경"),
    "체험·관광상품": (
        r"농어?촌\s*체험|농촌\s*관광|농촌\s*여행|농촌\s*일손\s*여행|체험\s*휴양|치유\s*농업|치유\s*관광|치유\s*농장|워케이션|체류형"
        r"|6차\s*산업|농촌\s*융복합|융복합\s*산업|농촌\s*교육\s*농장|교육\s*농장|생활\s*인구|한\s*달\s*살기|돌리네|람사르|습지|농어촌\s*인성|농촌\s*신활력",
        r"체험\s*프로그램|관광\s*상품|관광\s*자원|특산물\s*가공|농산물\s*가공|농식품\s*가공|여행\s*상품|생태\s*관광|야간\s*관광|로컬\s*푸드|웰니스"),
    "공모전·시상": (
        r"우수\s*마을|행복\s*농촌|농촌\s*관광\s*[^\n]{0,12}(공모전|경진대회)|로컬\s*콘텐츠|마을\s*기업\s*[^\n]{0,10}(경진|우수|선정)"
        r"|행복마을\s*콘테스트|관광\s*[^\n]{0,12}공모전",
        r"공모전|경진\s*대회|콘테스트|시상|포상|아이디어\s*공모"),
    "홍보·판로": (
        r"스마트\s*플레이스|온라인\s*예약|홍보\s*영상|직거래|패키지\s*디자인|포장\s*(디자인|재\s*(지원|제작))|라이브\s*커머스|안테나숍"
        r"|장터|특판|농특산물\s*[^\n]{0,10}(홍보|판로|판매)",
        r"판로|마케팅|홍보\s*지원|유튜브|입점|온라인\s*판매|브랜드\s*개발|박람회|기획전|(홍보|판매)\s*부스"),
}

# 신청 자격: (패턴, 점수, 설명) - 위에서부터 처음 맞는 것을 적용
ELIGIBILITY = [
    (r"(농어?촌\s*)?체험\s*(휴양\s*)?마을|도시와\s*농어?촌\s*간의\s*교류", 20, "농촌체험휴양마을이 직접 언급됨"),
    (r"마을\s*기업|마을회|마을\s*공동체|주민\s*공동체|마을\s*법인|마을\s*단위|마을\s*주민|마을\s*만들기", 15, "마을 공동체 대상"),
    (r"영농\s*조합\s*법인|농업\s*법인|농업\s*경영체|농촌\s*융복합|6차\s*산업|농업인\s*단체|농촌\s*관광\s*경영체", 12,
     "영농조합법인·농업경영체 대상"),
    (r"비영리|사회적\s*(기업|경제|협동조합)|협동조합|단체|관광\s*사업(자|체)", 8, "단체·법인 대상 가능"),
    (r"농업인|농가|농촌|관광", 5, "농촌·관광 분야"),
]

# 우리 마을이 신청할 수 없는 유형. 제목에 있으면 제외한다.
EXCLUDE_TITLE = [
    (r"안전\s*점검|자동차|조선\s*산업|정보\s*통신|일자리\s*박람회|일\s*경험|입점자", "마을 운영과 무관한 분야"),
    (r"융자|대출|이차\s*보전|이자\s*지원|신용\s*보증|특례\s*보증|상생보험|자금|펀드|투자\s*유치|IR\b", "융자·대출·금융"),
    (r"소상공인|소공인|전통\s*시장|상점가|자영업|카드\s*수수료|배달\s*앱", "도시 소상공인 대상"),
    (r"R\s*&\s*D|연구\s*개발|기술\s*개발|기술\s*이전|시제품|스마트\s*공장|제조\s*(기업|업|혁신)|뿌리\s*산업|반도체|이차\s*전지|배터리|철강"
     r"|방산|모빌리티|소재\s*부품|바이오|의료\s*기기|로봇|블록체인|소프트웨어|인공지능\s*(기업|솔루션)|AI\s*(기업|솔루션|바우처)|ICT|특허|지식\s*재산",
     "제조·IT·R&D 대상"),
    (r"수출|해외|글로벌|무역|통상|한국관|바이어|FTA|규격\s*인증|국외|일본|중국|아시아|중동|유럽|미주", "수출·해외 진출"),
    (r"창업|스타트업|벤처|입주\s*기업|액셀러레이|보육\s*센터", "개인·기업 창업"),
    (r"청년\s*(농|어|정착|인턴|일자리|월세|주거|근로|도전|후계|귀농)|후계\s*농|후계농", "청년 개인 대상"),
    (r"축산|가축|사료|양돈|한우|낙농|HACCP|도축|어업|어선|수산|양식|해양|(?<!농)어촌|천일염|염전", "축산·수산 분야"),
    (r"농작업\s*대행|농기계|비료|농약|종자|병해충|직불금|직불제|시설\s*원예|스마트\s*팜|벼\b|과수|축사|농약|면세유|농자재|사과|과원|밭작물|임산물|산림\s*소득", "영농 생산 지원"),
    (r"어린이집|유치원|육아|보육|노인\s*일자리|장애인\s*(활동|일자리)|요양|장학|예방\s*접종|임산부|출산|다문화|병원|의료기관|환자", "복지·보건 분야"),
    (r"전기\s*자동차|전기차|수소|경유차|배출\s*가스|태양광|보일러|굴뚝|슬레이트|석면|미세\s*먼지|대기\s*오염|폐기물|폐수|악취|신재생|에너지\s*(이용|효율)|지열", "환경·에너지 설비"),
]

# 공고이긴 하지만 '지원사업·공모'가 아닌 행정 문서. 예외 없이 제외한다.
NOT_OPPORTUNITY = (
    r"공시\s*송달|반송|과태료|체납|압류|공매|행정\s*처분|시정\s*명령|사전\s*통지|청문|직권\s*(말소|폐업)|폐업|채용|기간제|공무직|임기제|합격자"
    r"|면접|필기|응시|입찰|낙찰|수의\s*계약|계약\s*체결|제안서\s*평가|제안\s*공모|용역|공람|열람|입법\s*예고|행정\s*예고|도로\s*(구역|점용|지정)|지적\s*재조사"
    r"|도시\s*관리\s*계획|실시\s*계획|환경\s*영향|분묘|하천|건축\s*(허가|물)|건설\s*(업|사업)|개발\s*행위|보상\s*계획|토지|수용|고시\s*지가|공시\s*지가"
    r"|선정\s*결과|심사\s*결과|평가\s*결과|결과\s*(공고|공개|발표|안내|알림|공지)|선정\s*(알림|통보)|최종\s*선정|심사위원|평가\s*위원|위원\s*(모집|공모)"
    r"|수상작|입상작|당선작|최종\s*결과|수행\s*기관|관리\s*기관|자문단|임원|이사\s*\)|설립\s*허가|지정\s*알림|등록\s*취소|지정\s*취소|정보\s*공개|주민\s*등록|무연고|유기\s*(동물|견)|이동\s*중지|방역|리콜|정전|단수|통제"
    r"|주차|교통|버스|위탁\s*운영|수탁|민간\s*위탁|매각|대부|임대|감사\s*결과|예산\s*(공고|서)|결산|조례|규칙\s*(안|공포)|사칭|휴관|휴무|선거"
    r"|수강생|특강|독서|도서관|서포터즈|기자단|홍보\s*대사|공개\s*검증|액셀러레이터\s*공모|연구\s*기관|사업\s*수행\s*기관|주관\s*기관"
)

# '지금 신청할 수 있는 기회'임을 보여주는 말
OPPORTUNITY = (
    r"모집|공모|지원\s*사업|보조\s*사업|보조금|지원금|신청|참여|선발|경진\s*대회|콘테스트|공모전|교육|컨설팅|대상자|사업자|육성|시상|포상|바우처|추진\s*계획|시범\s*사업|지정\s*(신청|계획|공고)|지원\s*(계획|공고)"
)

# 넓은 말(교육생·공모전·마케팅 등)만 걸린 공고는 아래 낱말이 함께 있어야 우리 마을과 관련 있다고 본다.
VILLAGE_CONTEXT = (r"농어?촌|농업|농가|농산물|농특산물|농식품|특산물|마을|관광|체험|숙박|민박|주민\s*(주도|참여|공동체)|로컬\s*(푸드|크리에이터)|마을\s*기업"
                   r"|사회적\s*(기업|경제)|협동조합")

# 외지 공고를 걸러내기 위한 지역명
OTHER_SIDO = (r"서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충북|충남|충청|전북|전남|전라|경남|경상남도|제주|전남광주")
GB_OTHER_SIGUNGU = (r"포항|경주|김천|안동|구미|영주|영천|상주|경산|의성|청송|영양군|영덕|청도|고령군|성주|칠곡|예천|봉화|울진|울릉|군위")

# ===========================================================================


def search(pattern: str, text: str) -> re.Match | None:
    return re.search(pattern, text, re.IGNORECASE)


def names_our_village(text: str) -> bool:
    return bool(search(r"(?<!어촌)(?<!어촌\s)체험\s*휴양\s*마을|농촌\s*체험\s*마을", text))


def exclusion_reason(title: str, body: str = "") -> str | None:
    """제외 사유를 돌려준다. 신청 가능한 공고면 None."""
    if search(NOT_OPPORTUNITY, title) or search(r"결과(를|을)?\s[^\n]{0,25}(공고|알려|안내|발표|게시)", body[:250]):
        return "지원사업·공모가 아닌 행정 공고"
    loan_pattern, loan_reason = EXCLUDE_TITLE[1]
    if search(loan_pattern, title):  # 융자는 체험휴양마을이 대상이어도 갚아야 하는 돈이라 뺀다.
        return loan_reason
    if names_our_village(title):
        return None
    for pattern, reason in EXCLUDE_TITLE:
        if search(pattern, title):
            # 체험휴양마을을 신청 대상으로 명시한 공고는 제목에 다른 업종이 있어도 살린다.
            return None if names_our_village(body) else reason
    return None


def is_detail_candidate(title: str) -> bool:
    """수집 단계에서 상세 본문을 받아볼 가치가 있는 제목인지 빠르게 판단한다."""
    if search(NOT_OPPORTUNITY, title) or region_mismatch(title, ""):
        return False
    if any(search(pattern, title) for pattern, _ in EXCLUDE_TITLE) and not names_our_village(title):
        return bool(search(r"농촌|마을|관광", title))
    return bool(search(OPPORTUNITY, title)) or bool(matched_categories(title, ""))


def region_mismatch(title: str, agency: str) -> bool:
    """다른 시·도나 경북의 다른 시·군에만 해당하는 공고인지 판단한다."""
    if "문경" in title or "문경" in agency:
        return False
    tag = re.match(r"\s*\[([^\]]+)\]\s*(.*)", title)
    if tag and re.fullmatch(rf"(?:(?:{OTHER_SIDO})[ㆍ·,\s]*)+", tag[1]):
        return True
    rest = tag[2] if tag else title
    if search(rf"[「『<]\s*({GB_OTHER_SIGUNGU})", rest):
        return True
    if search(rf"^(20\d\d년\s*)?({GB_OTHER_SIGUNGU})(시|군)?\b", rest) or search(rf"({GB_OTHER_SIGUNGU})(시|군)\s", rest):
        return True
    if search(rf"^(20\d\d년?\s*)?({OTHER_SIDO})(특별|광역|도|시|권|관광|\s)", rest):
        return True
    # 보조금24는 기관명이 '경상북도 김천시'처럼 시·군까지 나온다.
    return bool(search(rf"^({OTHER_SIDO})", agency.strip()) or search(rf"({GB_OTHER_SIGUNGU})(시|군)?(\s|$)", agency))


def region_tier(source: str, title: str, agency: str, department: str) -> int:
    text = f"{title} {agency} {department}"
    if source.startswith("mungyeong") or "문경" in text:
        return 1
    if source in ("gyeongbuk_gosi", "gbfood", "gepa") or search(r"경상북도|경북", text):
        return 2
    if source in ("mafra", "welchon", "mcst", "touraz", "mois", "mss"):
        return 3
    if search(r"농림축산식품부|농촌진흥청|농어촌공사|문화체육관광부|관광공사|행정안전부|중소벤처기업부|산림청|농식품|[부처청]$", agency):
        return 3
    return 0


def matched_categories(title: str, body: str) -> list[tuple[str, int, list[str]]]:
    """(카테고리, 점수, 탐지 키워드). 제목의 핵심어를 가장 크게 본다."""
    results = []
    for name, (core, support) in CATEGORIES.items():
        points, words = 0, []
        for pattern, text, value in ((core, title, 22), (support, title, 12), (core, body, 10), (support, body, 4)):
            match = search(pattern, text)
            if match:
                points += value
                words.append(re.sub(r"\s+", " ", match[0]).strip())
        if points:
            results.append((name, min(points, 30), list(dict.fromkeys(words))))
    return sorted(results, key=lambda row: -row[1])


def score_notice(title: str, body: str, tier: int, target: str = "") -> dict:
    """target: 첨부 공고문에서 읽은 신청 자격. 첨부 전체를 쓰면 스치듯 나온 말에 점수가 붙어 이 부분만 본다."""
    categories = matched_categories(title, body)
    keyword_points = min(40, sum(points for _, points, _ in categories))

    text = f"{title}\n{body}\n{target}"
    eligibility_points, eligibility_note = 0, "신청 자격을 공고문에서 확인해야 함"
    for pattern, points, note in ELIGIBILITY:
        if search(pattern, text):
            eligibility_points, eligibility_note = points, note
            break

    penalty, penalty_note = 0, ""
    if not names_our_village(text):
        if search(r"중소기업|기업", title):
            penalty, penalty_note = 15, "기업 대상 사업"
        elif search(r"만\s*\d{2}\s*세\s*(이상)?[^\n]{0,12}(이하|미만)[^\n]{0,20}(청년|농업인)|예비\s*창업자", body):
            penalty, penalty_note = 20, "연령 제한이 있는 개인 대상"

    total = REGION_POINTS[tier] + keyword_points + eligibility_points - penalty
    reasons = [f"관할 {REGION_NAMES[tier]} +{REGION_POINTS[tier]}", f"수요 키워드 +{keyword_points}",
               f"{eligibility_note} +{eligibility_points}"]
    if penalty:
        reasons.append(f"{penalty_note} -{penalty}")
    # 본문에 스치듯 나온 낱말만으로 태그가 붙지 않도록 10점 이상만 표시한다.
    tags = [name for name, points, _ in categories if points >= 10]
    return {
        "relevance_score": max(0, min(100, total)),
        "categories": tags,
        "keywords": list(dict.fromkeys(word for name, _, words in categories if name in tags for word in words))[:6],
        "score_reasons": reasons,
        "eligibility": ("신청 가능성 높음" if eligibility_points >= 15 and not penalty
                        else "자격 확인 필요" if eligibility_points >= 8 and not penalty else "자격 불확실"),
    }


# --------------------------------------------------------------------------- 본문에서 핵심 정보 추출

# 두 자리 연도는 '26처럼 따옴표가 있거나 2로 시작할 때만 인정한다. '11. 6. 17:00'의 11을 연도로 읽지 않기 위해서다.
DATE = r"(?:(20\d{2}|[’'‘`]\s*\d{2}|2\d(?=\s*[.\-/]\s*\d{1,2}\s*[.\-/]\s*\d{1,2}))\s*[.년\-/]\s*)?(\d{1,2})\s*[.월\-/]\s*(\d{1,2})\s*(?:일|\.)?"
PERIOD_LABEL = (r"(?:신청|접수|모집|공모|응모|제출|참가\s*신청|원서\s*접수|공고)\s*(?:및\s*접수\s*)?(?:기\s*간|기\s*한|일\s*정|마\s*감(?:일)?)")


def _to_date(year: str | None, month: str, day: str, fallback_year: int) -> date | None:
    digits = re.sub(r"\D", "", year or "")
    value = int(digits) if digits else fallback_year
    try:
        return date(value + 2000 if value < 100 else value, int(month), int(day))
    except ValueError:
        return None


def extract_period(body: str, posted: str | None) -> tuple[str | None, str | None]:
    """'접수기간: 2026. 12. 15.(화) ~ 12. 18.(금)' 같은 표기에서 시작일·마감일을 뽑는다."""
    base_year = int(posted[:4]) if posted else datetime.now(KST).year
    labels = sorted(re.finditer(PERIOD_LABEL, body), key=lambda m: m[0].replace(" ", "").startswith("공고"))
    # 일정표처럼 '신청 접수' 바로 뒤에 날짜만 나오는 형식
    labels += re.finditer(r"(?:신청|접수|모집|응모)\s*[:：)]?\s*(?=(?:20\d{2}|[’'‘]\d{2}|\d{1,2}\s*[.월]\s*\d))", body)
    for label in labels:
        window = re.sub(r"\([^)]{0,8}\)", "", body[label.end():label.end() + 110])  # (화) 등 요일 제거
        until = re.search(rf"[~∼～\-–]\s*{DATE}", window)
        first = re.search(DATE, window)
        if until and first:
            end_has_own_start = first.start() >= until.start()
            start = None if end_has_own_start else _to_date(first[1], first[2], first[3], base_year)
            end = _to_date(until[1], until[2], until[3], start.year if start else base_year)
            if start and end and end < start and not until[1]:
                end = end.replace(year=end.year + 1)  # 12월 ~ 이듬해 1월
            if end and (not start or end >= start):
                return (start.isoformat() if start else None), end.isoformat()
            continue  # 기간 표기를 해석하지 못했으면 시작일을 마감일로 오인하지 않도록 넘어간다
        deadline = re.search(rf"{DATE}[^\n]{{0,15}}?까지", window)
        if deadline:
            end = _to_date(deadline[1], deadline[2], deadline[3], base_year)
            if end:
                return None, end.isoformat()
    return None, None


NOT_A_VALUE = r"(?:및|자\b|자를|자의|선정|제외|에\s|은\s|는\s|을\s|를\s|이\s|의\s|여부|확인)"


def extract_field(body: str, labels: str, limit: int = 160) -> str:
    """'지원대상: …' 항목의 내용. 쌍점이 있는 항목을 먼저 찾고, 없으면 띄어쓰기로 구분된 항목을 본다."""
    lead = r"(?:^|\n)[^\w\n]{0,6}(?:\d{1,2}|[가-하])?[^\w\n]{0,4}"
    tail = r"자?(?:\s*및\s*(?:자격|요건|방법|내용|규모))?"
    value = r"([^\n]+(?:\n[^\n]+)?)"
    match = (re.search(rf"{lead}(?:{labels}){tail}\s*[)\]】]?\s*[:：]\s*{value}", body)
             or re.search(rf"{lead}(?:{labels})\s*[)\]】]?[\s\-]+(?!{NOT_A_VALUE}){value}", body))
    if not match:
        return ""
    first, _, second = match[1].partition("\n")
    if re.match(r"\W*(?:(?:\d{1,2}|[가-하])[.)]\s*)?[가-힣][가-힣\s]{1,11}\s*(?:[:：]|$)", second):  # 다음 줄이 새 항목이면 버린다
        second = ""
    text = re.sub(r"\s+", " ", f"{first} {second}").strip(" :-·○□-◦")
    if len(text) < 2 or re.fullmatch(r"(?:사업|신청|지원)\s*[가-힣]{2}", text):  # '사업위치' 같은 표 머리글
        return ""
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def readable_amount(text: str) -> str:
    """공문식 '175,000천원', '20백만원'을 '1억 7,500만원', '2,000만원'으로 바꾼다."""
    match = re.search(r"(\d[\d,]*)\s*(천|백만)\s*원$", text)
    if not match:
        return text
    value = int(match[1].replace(",", ""))
    total = value // 10 if match[2] == "천" else value * 100  # 만원 단위
    if not total:
        return text
    parts = [f"{total // 10000}억" if total >= 10000 else "", f"{total % 10000:,}만원" if total % 10000 else "원"]
    return text[:match.start()] + " ".join(part for part in parts if part).replace("억 원", "억원")


def extract_amount(text: str) -> str:
    number = r"\d[\d,.]*\s*(?:억\s*(?:\d[\d,]*\s*(?:천|백)?\s*만)?|천\s*만|백\s*만|만|천)?\s*원"
    for pattern in (rf"(?:최대|총|개소당|마을당|팀당|업체당|1?개?소당)\s*{number}", rf"(?:지\s*원|보조|사업비|시상|상금)[^\n]{{0,25}}?{number}"):
        match = re.search(pattern, text)
        if match:
            found = re.search(rf"(?:최대|총|개소당|마을당|팀당|업체당)?\s*{number}", match[0])
            return readable_amount(re.sub(r"\s+", " ", found[0]).strip()) if found else ""
    return ""


def summarize(title: str, body: str) -> str:
    """외부 AI 없이, 본문에서 사업 내용을 설명하는 문장을 골라 요약한다."""
    squeeze = lambda value: re.sub(r"\W+", "", value)
    candidates = []
    for order, line in enumerate(body.split("\n")[:60]):
        line = re.sub(r"^[\s\-·○□◦※*☞▶■●ㅇ]*(?:(?:\d{1,2}|[가-하])[.)]\s*)?", "", line).strip()
        # 제목을 되풀이하는 줄은 요약에 보탬이 되지 않는다.
        extra = squeeze(line).replace(squeeze(title), "")
        if len(line) < 18 or len(extra) < 12 or extra in squeeze(title) or re.match(r"사\s*업\s*명|교\s*육\s*명", line) or re.match(r"(붙임|첨부|문\s*의|접\s*수\s*처|담당|제?\s*20\d\d\s*[-–]\s*\d+)", line):
            continue
        weight = 3 * bool(search(r"지원|모집|공모|선정|육성", line)) + 2 * bool(search(r"마을|농촌|체험|관광|농업", line))
        weight += 2 * bool(re.search(r"(니다|바랍니다|합니다)\.?", line)) - order * 0.15
        candidates.append((weight, order, line))
    best = sorted(sorted(candidates, reverse=True)[:2], key=lambda row: row[1])
    text = " ".join(line for _, _, line in best)
    return text if len(text) <= 220 else text[:220].rstrip() + "…"


# --------------------------------------------------------------------------- 조립

def process(raw: dict) -> tuple[dict | None, str]:
    """원본 공고 하나를 정제한다. (공고 또는 None, 제외 사유)"""
    title = re.sub(r"\s+", " ", raw["title"]).strip()
    body, agency = raw.get("body") or "", raw.get("agency") or ""

    if region_mismatch(title, agency):
        return None, "다른 지역 대상"
    reason = exclusion_reason(title, body)
    if reason:
        return None, reason
    if not search(OPPORTUNITY, title) and not search(r"모집|공모|신청\s*(기간|방법|접수)|접수\s*기간", body):
        return None, "모집·신청 내용 없음"

    attached = raw.get("attachment_text") or ""

    def field(labels: str) -> str:
        return extract_field(body, labels) or extract_field(attached, labels)

    target = field(r"(?:지원|신청|모집|참가|참여|응모|사업)\s*(?:대\s*상|자\s*격)(?:\s*및\s*자격)?")
    tier = region_tier(raw["source"], title, agency, raw.get("department") or "")
    scored = score_notice(title, body, tier, target)
    if not scored["categories"]:
        return None, "마을 수요 분야와 무관"
    if not any(search(core, f"{title}\n{body}") for core, _ in CATEGORIES.values()) and not search(VILLAGE_CONTEXT, title):
        # 본문에 '관광과' 같은 부서명이 스치는 경우가 많아, 제목이 아니면 두 번 이상 나와야 인정한다.
        if len(re.findall(VILLAGE_CONTEXT, body)) < 2:
            return None, "농촌·마을·관광과 관련 없음"
    if scored["relevance_score"] < MIN_SCORE:
        return None, f"적합도 {MIN_SCORE}점 미만"

    start, end = raw.get("start_date"), raw.get("end_date")
    deadline_from_file = False
    if not end:
        found_start, end = extract_period(body, raw.get("posted_date"))
        if not end and attached:
            found_start, end = extract_period(attached, raw.get("posted_date"))
            deadline_from_file = bool(end)
        start = found_start or start

    contact = raw.get("contact") or ""
    if not contact:
        phone = re.search(r"0\d{1,2}[-)\s.]\s?\d{3,4}[-\s.]\d{4}", body)
        contact = phone[0] if phone else ""
    return {
        "id": raw["id"], "source": raw["source"], "title": title, "url": raw["url"],
        "agency": agency, "department": raw.get("department") or "",
        "region_tier": tier, "region": REGION_NAMES[tier],
        **scored,
        "summary": summarize(title, body),
        "target": target,
        "support": field(r"(?:지\s*원\s*내\s*용|지원\s*사항|사업\s*내용|시상\s*내[용역]|지원\s*규모)"),
        "how_to_apply": field(r"(?:신청|접수|응모|제출)\s*(?:방\s*법|처|장소)"),
        "amount": extract_amount(f"{title}\n{body}") 
                  # 첨부 전체에는 참가비·한도 등 다른 금액이 섞여 있어 지원금 항목만 본다.
                  or extract_amount("지원 " + extract_field(attached, r"(?:지\s*원\s*(?:금\s*액|액|금|규\s*모|한\s*도|내\s*용)|사\s*업\s*비|시\s*상\s*금)")),
        "attachments": raw.get("attachment_names") or [], "deadline_from_file": deadline_from_file,
        "contact": contact,
        "posted_date": raw.get("posted_date"), "start_date": start, "end_date": end,
        "ongoing": bool(raw.get("ongoing")) and not end,
        "is_sample": bool(raw.get("is_sample")),
    }, ""


def is_active(item: dict, today: date) -> bool:
    if item["end_date"]:
        return item["end_date"] >= (today - timedelta(days=KEEP_CLOSED_DAYS)).isoformat()
    if item["ongoing"]:
        return item["last_seen"] >= (today - timedelta(days=KEEP_UNSEEN_DAYS)).isoformat()
    basis = item["posted_date"] or item["first_seen"]
    return basis >= (today - timedelta(days=KEEP_UNDATED_DAYS)).isoformat()


def title_key(title: str) -> str:
    """같은 사업이 여러 게시판에 실릴 때 한 건으로 묶기 위한 정규화 제목."""
    text = re.sub(r"^\s*\[[^\]]*\]", "", title)
    text = re.sub(r"\((?:[^)]*(?:연장|수정|변경|재공고|추가)[^)]*)\)", "", text)
    text = re.sub(r"재공고|연장\s*공고|수정\s*공고|변경\s*공고|공고|안내|알림|모집|경상북도|경북|문경시|새글", "", text)
    return re.sub(r"[\W_]+", "", text).lower()


def deduplicate(items: list[dict]) -> list[dict]:
    """같은 사업은 최신 게시글을 남기되, 게시일이 같으면 관할이 가깝고 점수가 높은 쪽을 남긴다."""
    ordered = sorted(items, key=lambda x: (x["posted_date"] or "", -(x["region_tier"] or 9), x["relevance_score"]),
                     reverse=True)
    kept: dict[str, dict] = {}
    for item in ordered:
        key = title_key(item["title"]) or item["id"]
        if key not in kept:
            kept[key] = item
            continue
        winner = kept[key]
        for field in ("start_date", "end_date", "amount", "target", "support", "how_to_apply", "contact", "summary"):
            if not winner[field]:
                winner[field] = item[field]
        winner["first_seen"] = min(winner["first_seen"], item["first_seen"])
    return list(kept.values())


def merge_sources(raw_data: dict, previous: dict) -> list[dict]:
    """GitHub와 마을 PC가 나눠 수집하므로, 이번에 못 읽은 기관은 다른 쪽이 최근에 읽은 결과를 이어받는다."""
    now = datetime.fromisoformat(raw_data["fetched_at"])
    before = {row["id"]: row for row in previous.get("meta", {}).get("sources", []) if row["id"] != "sample"}

    def hours_since_success(row: dict) -> float:
        stamp = row.get("last_success")
        return (now - datetime.fromisoformat(stamp)).total_seconds() / 3600 if stamp else float("inf")

    merged = {}
    for row in raw_data["sources"]:
        old = before.get(row["id"], {})
        if row["status"] == "error" and old.get("status") == "ok" and hours_since_success(old) <= CARRY_HOURS:
            merged[row["id"]] = old
        else:
            last = raw_data["fetched_at"] if row["status"] == "ok" else old.get("last_success")
            merged[row["id"]] = {**row, "last_success": last}
    if not raw_data.get("only"):
        return list(merged.values())
    for key, old in before.items():  # 일부 기관만 수집했으면 나머지 기관의 상태는 그대로 둔다
        if key not in merged and old["status"] == "ok" and hours_since_success(old) > STALE_HOURS:
            old = {**old, "status": "error", "message": "이틀 넘게 수집되지 않음"}
        merged.setdefault(key, old)
    order = list(before)
    return sorted(merged.values(), key=lambda row: order.index(row["id"]) if row["id"] in order else len(order))


def build(raw_data: dict, previous: dict, today: date) -> tuple[dict, dict[str, int]]:
    """이번 수집분과 기존 공고를 합친다.

    목록에서 밀려났거나 출처 접속에 실패한 공고도 마감 전이면 그대로 유지한다.
    """
    now_seen = today.isoformat()
    old = {item["id"]: item for item in previous.get("notices", [])
           if item.get("is_sample") == bool(raw_data.get("is_sample"))}
    excluded: dict[str, int] = {}
    merged, rejected = {}, set()
    for raw in raw_data["notices"]:
        item, reason = process(raw)
        if item is None:
            rejected.add(raw["id"])
            excluded[reason] = excluded.get(reason, 0) + 1
            continue
        item["first_seen"] = old.get(item["id"], {}).get("first_seen", now_seen)
        item["last_seen"] = now_seen
        merged[item["id"]] = item
    for key, item in old.items():
        if key not in merged and key not in rejected:
            merged[key] = item

    notices = deduplicate([item for item in merged.values() if is_active(item, today)])
    notices.sort(key=lambda x: (-x["relevance_score"], x["end_date"] or "9999", x["title"]))

    sources = merge_sources(raw_data, previous)
    return {
        "meta": {"generated_at": raw_data["fetched_at"], "is_sample": bool(raw_data.get("is_sample")),
                 "collected_count": sum(row["count"] for row in sources), "notice_count": len(notices), "sources": sources},
        "notices": notices,
    }, excluded


def save(raw_data: dict) -> dict[str, int]:
    previous = json.loads(OUT_PATH.read_text(encoding="utf-8")) if OUT_PATH.exists() else {}
    result, excluded = build(raw_data, previous, datetime.now(KST).date())
    OUT_PATH.parent.mkdir(exist_ok=True)
    OUT_PATH.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"수집 {result['meta']['collected_count']}건 → 선별 {len(result['notices'])}건: {OUT_PATH}")
    return excluded


def main() -> int:
    if not RAW_PATH.exists():
        print("data/raw_notices.json 이 없습니다. 먼저 fetch_notices.py 를 실행하세요.")
        return 1
    excluded = save(json.loads(RAW_PATH.read_text(encoding="utf-8")))
    for reason, count in sorted(excluded.items(), key=lambda row: -row[1]):
        print(f"  제외 {count:>4}건  {reason}")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
