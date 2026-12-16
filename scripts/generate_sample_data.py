"""화면과 선별 로직을 바로 시험해 볼 수 있는 가상 공고를 만든다.

실제 공고가 아니다. 모든 제목에 [샘플]이 붙고 대시보드에도 샘플 안내가 표시된다.
실제 수집 데이터가 이미 있으면 덮어쓰지 않는다 (--force 로만 교체).

사용법:
    python scripts/generate_sample_data.py [--force]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta

from filter_and_score import KST, OUT_PATH, save

NOW = datetime.now(KST)

# (출처, 기관, 부서, 제목, 게시 며칠 전, 마감 며칠 후, 링크, 본문)
SAMPLES = [
    ("mungyeong_gosi", "문경시청", "농촌활력과", "농촌체험휴양마을 사무장 활동비 지원사업 신청 안내", 3, 12,
     "https://www.gbmg.go.kr/",
     "관내 농촌체험휴양마을의 안정적인 운영을 위해 사무장 인건비를 지원하는 사업의 신청을 받습니다.\n"
     "지원대상: 도시와 농어촌 간의 교류촉진에 관한 법률에 따라 지정된 농촌체험휴양마을\n"
     "지원내용: 사무장 활동비 월 최대 200만원 (자부담 별도)\n신청방법: 읍면 행정복지센터 방문 접수"),
    ("mungyeong_gosi", "문경시청", "관광진흥과", "체험휴양마을 노후 숙박시설 개보수 지원사업 공고", 6, 4,
     "https://www.gbmg.go.kr/",
     "체험객 안전과 편의를 위해 마을 공동 숙박시설의 개보수와 소방 설비 설치를 지원합니다.\n"
     "지원대상: 체험휴양마을을 운영하는 마을법인 또는 영농조합법인\n지원내용: 개소당 최대 3,000만원\n"
     "신청방법: 시청 방문 또는 우편 접수"),
    ("mungyeong_news", "문경시농업기술센터", "농업기술센터", "치유농업 체험 프로그램 개발 교육생 모집", 1, 20,
     "https://www.gbmg.go.kr/",
     "농촌 체험농장과 마을을 대상으로 치유농업 프로그램 기획 교육과 컨설팅을 진행합니다.\n"
     "모집대상: 관내 농업인, 농촌체험휴양마을 운영자\n지원내용: 교육비 전액 지원"),
    ("gyeongbuk_gosi", "경상북도청", "농촌활력과", "경상북도 농촌 워케이션 체류형 관광 운영마을 공모", 5, 25,
     "https://www.gb.go.kr/",
     "농촌에 머물며 일하는 워케이션 프로그램을 운영할 마을을 공모합니다.\n"
     "지원대상: 도내 농촌체험휴양마을, 마을기업\n지원내용: 마을당 최대 5,000만원"),
    ("gbfood", "경북농촌융복합산업지원센터(경북유통교육진흥원)", "", "농촌융복합산업 농특산물 직거래 장터 참여업체 모집", 2, 8,
     "https://gbfood.or.kr/",
     "도내 농촌융복합산업 인증 경영체의 판로 확대를 위해 직거래 장터 참여업체를 모집합니다.\n"
     "모집대상: 영농조합법인, 농업회사법인\n지원내용: 판매 부스와 홍보물 제작 지원"),
    ("welchon", "한국농어촌공사(웰촌)", "", "농촌관광 프로그램 공모전 참가마을 모집", 8, 30,
     "https://www.welchon.com/",
     "우수한 농촌체험 프로그램을 발굴하기 위한 공모전을 개최합니다.\n"
     "응모자격: 농촌체험휴양마을, 농촌관광 경영체\n시상내역: 대상 상금 500만원"),
    ("mafra", "농림축산식품부", "농촌경제과", "행복농촌 만들기 콘테스트 참가 신청 안내", 10, 45,
     "https://www.mafra.go.kr/",
     "마을 주민이 함께 이룬 성과를 나누는 콘테스트에 참가할 우수마을을 모집합니다.\n지원대상: 주민이 주도하는 마을 공동체"),
    ("mcst", "문화체육관광부", "관광정책과", "로컬콘텐츠 관광상품 개발 공모", 4, 15,
     "https://www.mcst.go.kr/",
     "지역 고유의 이야기를 담은 체류형 관광상품을 개발할 단체를 공모합니다.\n지원대상: 비영리단체, 협동조합, 마을기업"),
    # 아래는 선별 단계에서 걸러져야 정상인 예시
    ("mss", "중소벤처기업부", "", "소상공인 정책자금 융자 지원 공고", 2, 20, "https://www.mss.go.kr/", "소상공인 대출 지원"),
    ("bizinfo", "경상북도", "", "제조기업 R&D 기술개발 지원사업 공고", 2, 20, "https://www.bizinfo.go.kr/", "제조업 대상"),
    ("bizinfo", "중소벤처기업부", "", "수출 바우처 참여기업 모집 공고", 2, 20, "https://www.bizinfo.go.kr/", "수출기업 대상"),
]


def build_raw() -> dict:
    notices = []
    for number, (source, agency, department, title, posted, due, url, body) in enumerate(SAMPLES, 1):
        notices.append({
            "id": f"sample-{number:02d}", "source": source, "title": f"[샘플] {title}", "url": url,
            "agency": agency, "department": department, "body": body, "is_sample": True,
            "posted_date": (NOW - timedelta(days=posted)).date().isoformat(),
            "start_date": (NOW - timedelta(days=posted)).date().isoformat(),
            "end_date": (NOW + timedelta(days=due)).date().isoformat(),
        })
    return {"fetched_at": NOW.isoformat(timespec="seconds"), "is_sample": True, "notices": notices,
            "sources": [{"id": "sample", "name": "샘플 데이터", "status": "ok", "count": len(notices), "message": ""}]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true", help="실제 수집 데이터가 있어도 샘플로 교체")
    force = parser.parse_args().force
    if OUT_PATH.exists() and not force:
        current = json.loads(OUT_PATH.read_text(encoding="utf-8"))
        if not current.get("meta", {}).get("is_sample"):
            print("실제 수집 데이터가 있어 샘플을 만들지 않았습니다. 교체하려면 --force 를 붙이세요.")
            return 0
    save(build_raw())
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
