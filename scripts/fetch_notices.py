"""공공 API와 주요 기관 게시판에서 공고를 수집해 data/raw_notices.json 으로 저장한다.

선별·점수화는 filter_and_score.py 가 맡는다. 여기서는 원문을 최대한 그대로 모으고,
출처별 성공/실패를 기록해 다음 단계가 실패한 출처의 기존 공고를 보존할 수 있게 한다.

사용법:
    python scripts/fetch_notices.py                 # 전체 수집
    python scripts/fetch_notices.py --only mungyeong_gosi,welchon
"""

from __future__ import annotations

import argparse
import html
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote_plus, urlencode, urljoin, urlparse
from xml.etree import ElementTree

import certifi
import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

from attachments import MAX_FILE_BYTES, pick_documents, read_text
from filter_and_score import is_detail_candidate, process

ROOT = Path(__file__).resolve().parent.parent
RAW_PATH = ROOT / "data" / "raw_notices.json"
CERT_DIR = Path(__file__).resolve().parent / "certs"
KST = timezone(timedelta(hours=9))
TODAY = datetime.now(KST).date()

LOOKBACK_DAYS = 120      # 이보다 오래된 게시글은 (마감일이 남아 있지 않으면) 수집하지 않음
REQUEST_DELAY = 0.3      # 기관 서버에 부담을 주지 않기 위한 요청 간격(초)
SLOW_HOSTS = {"www.bizinfo.go.kr": 1.5}  # 짧은 시간에 60번쯤 요청하면 접속을 막는 곳은 더 천천히 읽는다
BIZINFO_BODY_DAYS = 30   # 기업마당은 최근 며칠 안에 올라온 공고의 본문을 읽을지
BODY_LIMIT = 6000
SOURCE_SECONDS = 8 * 60  # 한 기관에 쓸 수 있는 최대 시간. 넘으면 그때까지 읽은 것만 쓰고 다음 기관으로 간다.
HANG_SECONDS = 60        # 제한 시간을 넘기고도 이만큼 더 응답이 없으면 그 기관을 포기한다.
PAGE_RETRY_WAITS = (20, 40)  # 목록이 중간에 끊기면 이만큼(초) 쉬었다가 같은 쪽을 다시 읽는다.
BODY_RESERVE = 180       # 남은 시간이 이보다 적으면 본문 읽을 시간을 남기려고 목록을 다시 읽지 않는다.
FAILURE_LIMIT = 4        # 상세 페이지가 이만큼 연달아 실패하면 그 기관의 나머지 본문은 포기한다.

load_dotenv(ROOT / ".env")


# --------------------------------------------------------------------------- 공통 도구

def build_ca_bundle() -> str:
    """문경시청 서버는 중간 인증서를 보내지 않아 기본 설정으로는 TLS 검증에 실패한다.

    검증을 끄지 않고, 누락된 공인 중간 인증서(scripts/certs)를 certifi 목록에 더한다.
    """
    parts = [Path(certifi.where()).read_text(encoding="utf-8")]
    parts += [p.read_text(encoding="utf-8") for p in sorted(CERT_DIR.glob("*.pem"))]
    handle = tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False, encoding="utf-8")
    with handle:
        handle.write("\n".join(parts))
    return handle.name


def make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept-Language": "ko-KR,ko;q=0.9",
    })
    session.verify = build_ca_bundle()
    return session


SESSION = make_session()


class SourceTimeout(requests.Timeout):
    """한 기관에 배정한 시간을 다 썼다."""


deadline = float("inf")  # run_source()가 기관마다 새로 정한다
progress = threading.local()  # 수집 스레드마다 '다 읽지 못한 이유'를 따로 적는다


def mark_partial(reason: str) -> None:
    progress.partial = getattr(progress, "partial", None) or reason


def check_deadline() -> None:
    if time.monotonic() > deadline:
        raise SourceTimeout("기관별 제한 시간 초과")


def read_body(response: requests.Response, limit: int | None = None) -> bytes | None:
    """본문을 나눠 받으며 시간을 확인한다. timeout은 조금씩 계속 보내는 느린 서버를 막지 못하기 때문이다."""
    data = bytearray()
    for chunk in response.iter_content(8192):
        data += chunk
        if limit and len(data) > limit:
            return None
        check_deadline()
    return bytes(data)


def polite_delay(url: str) -> float:
    return SLOW_HOSTS.get(urlparse(url).hostname or "", REQUEST_DELAY)


def request(url: str, params: dict | None = None) -> requests.Response:
    last_error: Exception | None = None
    for attempt in range(3):
        check_deadline()
        try:
            time.sleep(polite_delay(url) + attempt * 2)
            response = SESSION.get(url, params=params, timeout=(10, 30), stream=True)
            response.raise_for_status()
            response._content = read_body(response)  # .text와 .json()이 이 값을 쓴다
            return response
        except SourceTimeout:
            raise
        except requests.RequestException as error:
            last_error = error
            status = getattr(error.response, "status_code", None)
            if status is not None and 400 <= status < 500:
                break
    raise last_error  # type: ignore[misc]


def get_soup(url: str, params: dict | None = None) -> BeautifulSoup:
    return BeautifulSoup(request(url, params).text, "html.parser")


def clean(text: str | None) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\xa0", " ")).strip()


def block_text(element) -> str:
    """문단 구분을 살린 본문 텍스트. 블록 태그에서만 줄을 나눠 글자가 쪼개지지 않게 한다."""
    if element is None:
        return ""
    for tag in element.find_all(["script", "style", "noscript", "button", "select"]):
        tag.decompose()
    for tag in element.find_all("br"):
        tag.replace_with("\n")
    for tag in element.find_all(["p", "div", "li", "tr", "dd", "dt", "h1", "h2", "h3", "h4", "h5"]):
        tag.append("\n")
    for tag in element.find_all(["td", "th"]):
        tag.append(" ")
    lines = (clean(line) for line in element.get_text().split("\n"))
    return "\n".join(line for line in lines if line)[:BODY_LIMIT]


def html_to_text(value: str | None) -> str:
    return block_text(BeautifulSoup(html.unescape(value or ""), "html.parser"))


def find_dates(text: str | None) -> list[str]:
    found = []
    for y, m, d in re.findall(r"(20\d{2})\s*[.\-/년]?\s*(\d{1,2})\s*[.\-/월]?\s*(\d{1,2})", text or ""):
        try:
            found.append(date(int(y), int(m), int(d)).isoformat())
        except ValueError:
            continue
    return found


def period(text: str | None) -> tuple[str | None, str | None]:
    dates = find_dates(text)
    if len(dates) >= 2:
        return dates[0], dates[1]
    if len(dates) == 1 and re.search(r"~\s*\D*20\d{2}", text or ""):
        return None, dates[0]
    return (dates[0], None) if dates else (None, None)


def notice(source: str, key: str, title: str, url: str, agency: str, **extra) -> dict:
    return {
        "id": f"{source}-{key}", "source": source, "title": clean(title), "url": url,
        "agency": clean(agency), "department": "", "posted_date": None,
        "start_date": None, "end_date": None, "ongoing": False, "body": "",
        "files": [], "attachment_text": "", "attachment_names": [], **extra,
    }


def is_ongoing(text: str | None) -> bool:
    """'상시 접수', '예산 소진시까지'처럼 마감일 없이 열려 있는 공고인지."""
    return bool(re.search(r"상시|소진|선착순|수시|연중", text or ""))


def is_recent(item: dict) -> bool:
    if item["ongoing"]:
        return True
    if item["end_date"]:
        return item["end_date"] >= TODAY.isoformat()
    cutoff = (TODAY - timedelta(days=LOOKBACK_DAYS)).isoformat()
    return not item["posted_date"] or item["posted_date"] >= cutoff


# --------------------------------------------------------------------------- 첨부파일

FILE_NAME = r"[^\n\r/\\'\"<>|]+?\.(?:hwpx|hwp|pdf)"
FILE_LINK = r"download\.(?:do|php)|filedown\.do|/comm/getFile"


def find_files(soup: BeautifulSoup, page_url: str) -> list[dict]:
    """상세 페이지에서 첨부파일 이름과 내려받기 주소를 찾는다. 기관마다 방식이 달라 나눠 처리한다."""
    files: dict[str, str] = {}
    for link in soup.find_all("a"):
        click = link.get("onclick") or ""
        if match := re.search(r"goDownload\('([^']+)',\s*'([^']+)',\s*'([^']+)'", click):  # 문경시 고시·공고
            # 이 서버는 경로의 '/'가 %2F로 바뀌면 400을 돌려주므로 그대로 둔다.
            user, system, path = (quote(value, safe="/") for value in match.groups())
            files["https://eminwon.gbmg.go.kr/emwp/jsp/ofr/FileDown.jsp"
                  f"?user_file_nm={user}&sys_file_nm={system}&file_path={path}"] = match[1]
        elif match := re.search(r"fn_egov_downFile\('([^']+)',\s*'([^']+)'", click):  # 문경시 새소식
            name = re.search(FILE_NAME, clean(link.get_text()), re.IGNORECASE)
            if name:
                files[urljoin(page_url, f"/cmm/fms/FileDown.do?atchFileId={match[1]}&fileSn={match[2]}")] = name[0]
        elif match := re.search(r"file_download\('([^']+)',\s*'([^']+)',\s*'([^']+)'", click):  # 문화체육관광부
            files[urljoin(page_url, "/servlets/eduport/front/upload/UplDownloadFile"
                          f"?pFileName={match[1]}&pRealName={match[2]}&pPath={match[3]}&pFlag=")] = unquote_plus(match[1])
        elif re.search(FILE_LINK, link.get("href") or "", re.IGNORECASE):  # 주소가 링크에 그대로 있는 기관들
            holder = link.find_parent(["li", "dl"])
            for text in (link.get_text(), link.get("title"), holder.get_text() if holder else ""):
                name = re.search(FILE_NAME, clean(text), re.IGNORECASE)
                if name:
                    files[urljoin(page_url, link["href"])] = re.sub(r"^(?:첨부파일|(?:hwpx?|pdf)\s*파일)\s+", "", clean(name[0]), flags=re.IGNORECASE)
                    break
    for file_id, number, name in re.findall(  # 경상북도청: 스크립트가 목록을 그린다
            r'putFileHtml\(\s*"(\w+)"\s*,\s*"(\d+)"\s*,\s*"([^"]+)"', str(soup)):
        files[urljoin(page_url, f"/file/readFile.do?fileId={file_id}&fileNo={number}")] = html.unescape(name)
    return [{"name": name, "url": url} for url, name in files.items()]


def download(url: str, referer: str) -> bytes:
    """첨부파일을 메모리로 받는다. 너무 큰 파일은 받다가 그만둔다."""
    page_host, file_host = urlparse(referer).hostname or "", urlparse(url).hostname or ""
    if file_host not in (page_host, "eminwon.gbmg.go.kr"):
        return b""
    check_deadline()
    time.sleep(polite_delay(url))
    with SESSION.get(url, headers={"Referer": referer}, timeout=(10, 30), stream=True) as response:
        response.raise_for_status()
        return read_body(response, MAX_FILE_BYTES) or b""


def add_attachments(item: dict) -> None:
    """1차 선별을 통과한 공고만 첨부 공고문을 읽는다."""
    if not item["files"] or process(item)[0] is None:
        return
    texts = []
    for file in pick_documents(item["files"]):
        try:
            text = read_text(download(file["url"], item["url"]))
        except requests.RequestException as error:
            print(f"    첨부 실패: {file['name'][:40]} ({type(error).__name__})")
            continue
        if text:
            texts.append(text)
            item["attachment_names"].append(file["name"])
        else:
            print(f"    첨부에서 글자를 읽지 못함: {file['name'][:40]}")
    item["attachment_text"] = "\n".join(texts)


def add_bodies(items: list[dict], selector: str | None, parse=None, wanted=None) -> list[dict]:
    """제목만으로 명백히 무관한 글은 건너뛰고, 나머지만 상세 페이지 본문을 채운다."""
    kept = [item for item in items if is_recent(item)]
    failures = 0
    for item in kept:
        if failures >= FAILURE_LIMIT:
            print("    상세 페이지가 연달아 실패해 나머지 본문은 건너뜀")
            mark_partial("본문을 다 읽지 못함")
            break
        if not is_detail_candidate(item["title"]) or (wanted and not wanted(item)):
            continue
        try:
            soup = get_soup(item["url"])
            if parse:
                parse(soup, item)
            item["files"] = find_files(soup, item["url"])  # block_text가 스크립트를 지우기 전에 찾는다
            if selector:
                item["body"] = block_text(soup.select_one(selector)) or item["body"]
            add_attachments(item)
            failures = 0
        except SourceTimeout:
            print("    제한 시간을 넘겨 나머지 본문은 건너뜀")
            mark_partial("본문을 다 읽지 못함")
            break
        except requests.RequestException as error:
            failures += 1
            print(f"    상세 페이지 실패: {item['title'][:40]} ({type(error).__name__})")
    return kept


def load_with_retry(load_page, page: int) -> list[dict]:
    """앞쪽을 잘 읽다가 끊긴 경우, 잠시 쉬었다가 같은 쪽을 다시 읽는다."""
    for wait in PAGE_RETRY_WAITS:
        try:
            return load_page(page)
        except SourceTimeout:
            raise
        except requests.RequestException as error:
            status = getattr(error.response, "status_code", None)
            if page == 1 or status == 404 or deadline - time.monotonic() < wait + BODY_RESERVE:
                raise
            print(f"    {page}쪽에서 {type(error).__name__}, {wait}초 뒤 다시 시도")
            time.sleep(wait)
    return load_page(page)


def collect_pages(load_page, pages: int, open_only: bool = False) -> list[dict]:
    """페이지를 순서대로 읽되, 새 글이 없거나 모두 오래된 글이면 멈춘다.

    open_only: 접수 중인 공고만 나오는 목록이면 오래된 글이 나와도 끝까지 읽는다.
    """
    items: dict[str, dict] = {}
    for page in range(1, pages + 1):
        try:
            rows = load_with_retry(load_page, page)
        except requests.HTTPError as error:
            if page > 1 and error.response.status_code == 404:  # 마지막 페이지를 지나면 404를 주는 곳이 있다
                break
            if not items:
                raise
            print(f"    {page}쪽에서 HTTP {error.response.status_code}, 앞쪽 {len(items)}건만 사용")
            mark_partial("목록을 읽다가 끊김")
            break
        except requests.RequestException as error:
            if not items:
                raise
            print(f"    {page}쪽에서 {type(error).__name__}, 앞쪽 {len(items)}건만 사용")
            mark_partial("목록을 읽다가 끊김")
            break
        fresh = [row for row in rows if row["id"] not in items]
        items.update((row["id"], row) for row in fresh)
        if not fresh or not (open_only or any(is_recent(row) for row in fresh)):
            break
    return list(items.values())


# --------------------------------------------------------------------------- 1순위: 문경시

MUNGYEONG = "https://www.gbmg.go.kr/portal"


def fetch_mungyeong_gosi() -> list[dict]:
    def load(page: int) -> list[dict]:
        soup = get_soup(f"{MUNGYEONG}/saeol/gosi/list.do",
                        {"mId": "0301060000", "recordCountPerPage": 100, "page": page})
        rows = []
        for tr in soup.select("table.gosi tbody tr"):
            link = tr.select_one("td.tit a")
            match = re.search(r"gosiView\('[^']*',\s*'[^']*',\s*'(\d+)'", link.get("onclick", "")) if link else None
            if not match:
                continue
            dates = find_dates(tr.select_one("td.date").get_text())
            rows.append(notice(
                "mungyeong_gosi", match[1], link.get_text(),
                f"{MUNGYEONG}/saeol/gosi/view.do?notAncmtMgtNo={match[1]}&mId=0301060000",
                "문경시청", department=clean(tr.select_one("td.dept").get_text()),
                contact=clean(tr.select_one("td.telno").get_text()),
                posted_date=dates[0] if dates else None))
        return rows
    return add_bodies(collect_pages(load, 6), ".view_cont")


def fetch_mungyeong_news() -> list[dict]:
    def load(page: int) -> list[dict]:
        soup = get_soup(f"{MUNGYEONG}/bbs/list.do",
                        {"ptIdx": 73, "mId": "0301010000", "recordCountPerPage": 50, "page": page})
        rows = []
        for tr in soup.select("tbody tr"):
            link = tr.select_one("td.list_tit a")
            match = re.search(r"'(\d+)',\s*'73'", link.get("onclick", "")) if link else None
            if not match:
                continue
            department = clean(tr.select_one("td.list_part").get_text())
            dates = find_dates(tr.select_one("td.list_date").get_text())
            rows.append(notice(
                "mungyeong_news", match[1], link.get_text(),
                f"{MUNGYEONG}/bbs/view.do?bIdx={match[1]}&ptIdx=73&mId=0301010000",
                "문경시농업기술센터" if "농업기술센터" in department else "문경시청",
                department=department, posted_date=dates[0] if dates else None))
        return rows
    return add_bodies(collect_pages(load, 5), ".view_cont")


# --------------------------------------------------------------------------- 2순위: 경상북도

def fetch_gyeongbuk_gosi() -> list[dict]:
    base = "https://www.gb.go.kr/page/10109/67.do"

    def load(page: int) -> list[dict]:
        soup = get_soup(base, {"pageIndex": page})
        rows = []
        for tr in soup.select("tbody tr"):
            link = tr.select_one("a.board_title")
            match = re.search(r"view\('(\d+)'\)", link.get("onclick", "")) if link else None
            if not match:
                continue
            for badge in link.select(".new_label"):
                badge.decompose()
            dates = find_dates(tr.find_all("td")[-1].get_text())
            query = urlencode({"importUrl": "/board/view.do", "pageDtlOrdrNo": 1,
                               "boardMngNo": 71, "boardNo": match[1]})
            rows.append(notice(
                "gyeongbuk_gosi", match[1], link.get_text(), f"{base}?{query}", "경상북도청",
                department=clean(tr.select_one(".cell_dept").get_text()),
                posted_date=dates[0] if dates else None))
        return rows
    return add_bodies(collect_pages(load, 15), ".sub_content")


def fetch_gbfood() -> list[dict]:
    """경상북도유통교육진흥원: 경북 농촌융복합산업(6차산업) 사업 공고가 올라오는 곳."""
    base = "https://gbfood.or.kr/bbs/board.php"

    def load(page: int) -> list[dict]:
        soup = get_soup(base, {"bo_table": "public01", "sca": "사업공고", "page": page})
        rows = []
        for link in soup.select(".bo_tit a[href*='wr_id=']"):
            key = parse_qs(urlparse(link["href"]).query)["wr_id"][0]
            rows.append(notice("gbfood", key, link.get_text(), f"{base}?bo_table=public01&wr_id={key}",
                               "경북농촌융복합산업지원센터(경북유통교육진흥원)"))
        return rows

    def parse(soup: BeautifulSoup, item: dict) -> None:
        stamp = re.search(r"(\d{2})-(\d{2})-(\d{2})", clean(str(soup.select_one(".if_date") or "")))
        if stamp:
            item["posted_date"] = f"20{stamp[1]}-{stamp[2]}-{stamp[3]}"

    items = add_bodies(collect_pages(load, 2), "#bo_v_con", parse)
    return [item for item in items if item["posted_date"] and is_recent(item)]


def fetch_gepa() -> list[dict]:
    soup = get_soup("https://www.gepa.kr/", {"page_id": 36})
    items: dict[str, dict] = {}
    for box in soup.select(".gallery-item-box"):
        link, title = box.select_one("a[href*='vid=']"), box.select_one(".mb-gallery-title-item")
        if not link or not title:
            continue
        key = parse_qs(urlparse(link["href"]).query)["vid"][0]
        start, end = period(clean(box.select_one(".gallery-date").get_text()))
        items[key] = notice("gepa", key, title.get_text(), f"https://www.gepa.kr/?page_id=36&vid={key}",
                            "경북경제진흥원", posted_date=start, start_date=start, end_date=end)
    return add_bodies(list(items.values()), "table.table-view")


# --------------------------------------------------------------------------- 3순위: 중앙부처·전국

def fetch_mafra() -> list[dict]:
    def load(page: int) -> list[dict]:
        soup = get_soup("https://www.mafra.go.kr/home/5108/subview.do", {"page": page})
        rows = []
        for tr in soup.select("tbody tr"):
            link = tr.select_one("a[href*='artclView']")
            match = re.search(r"/(\d+)/artclView", link["href"]) if link else None
            if not match:
                continue
            for badge in link.select(".new"):
                badge.decompose()
            dates = find_dates(tr.select_one(".date").get_text())
            rows.append(notice("mafra", match[1], link.get_text(),
                               urljoin("https://www.mafra.go.kr", link["href"]), "농림축산식품부",
                               department=clean(tr.select_one(".name").get_text()),
                               posted_date=dates[0] if dates else None))
        return rows
    return add_bodies(collect_pages(load, 8), ".view_contents")


def fetch_welchon() -> list[dict]:
    base = "https://www.welchon.com/web/lay1/bbs/S1T223C224/A/2/"
    rows = []
    for tr in get_soup(base + "list.do").select("tbody tr"):
        link = tr.select_one("a[href*='article_seq=']")
        if not link:
            continue
        key = re.search(r"article_seq=(\d+)", link["href"])[1]
        dates = find_dates(tr.get_text(" "))
        rows.append(notice("welchon", key, link.get_text(), f"{base}view.do?article_seq={key}",
                           "한국농어촌공사(웰촌)", posted_date=dates[-1] if dates else None))
    return add_bodies(rows, ".view-cont")


def fetch_mcst() -> list[dict]:
    base = "https://www.mcst.go.kr/site/s_notice/notice/"

    def load(page: int) -> list[dict]:
        rows = []
        for tr in get_soup(base + "noticeList.jsp", {"pCurrentPage": page}).select("tbody tr"):
            link = tr.select_one("a[href*='pSeq=']")
            if not link:
                continue
            key = re.search(r"pSeq=(\d+)", link["href"])[1]
            dates = find_dates(tr.select_one("[aria-label='게시일']").get_text())
            rows.append(notice("mcst", key, link.get("title") or link.get_text(),
                               f"{base}noticeView.jsp?pSeq={key}", "문화체육관광부",
                               posted_date=dates[0] if dates else None))
        return rows
    return add_bodies(collect_pages(load, 4), ".view_con")


def fetch_touraz() -> list[dict]:
    """한국관광공사 투어라즈 공고·공모. 링크의 암호화 값이 매번 바뀌므로 제목+등록일로 식별한다."""
    items = []
    for li in get_soup("https://touraz.kr/announcementList").select("li"):
        link = li.select_one(".subject a[href*='pssrpView']")
        if not link:
            continue
        info = {clean(dl.dt.get_text()): clean(dl.dd.get_text()) for dl in li.select("dl") if dl.dt and dl.dd}
        start, end = period(info.get("신청기간"))
        posted = (find_dates(info.get("등록일")) or [start])[0]
        title = clean(link.get_text())
        key = f"{posted}-" + re.sub(r"\W+", "", title)[:40]
        items.append(notice("touraz", key, title, urljoin("https://touraz.kr", link["href"]), "한국관광공사",
                            department=info.get("담당부서", ""), posted_date=posted,
                            start_date=start, end_date=end))
    return add_bodies(items, ".view-content")


def fetch_mois() -> list[dict]:
    base = "https://www.mois.go.kr/frt/bbs/type013/"
    board = "BBSMSTR_000000000006"

    def load(page: int) -> list[dict]:
        rows = []
        soup = get_soup(base + "commonSelectBoardList.do", {"bbsId": board, "pageIndex": page})
        for tr in soup.select("tbody tr"):
            link = tr.select_one("a[href*='nttId=']")
            if not link:
                continue
            key = re.search(r"nttId=(\d+)", link["href"])[1]
            cells = [clean(td.get_text()) for td in tr.find_all("td")]
            dates = find_dates(" ".join(cells[-2:]))
            rows.append(notice("mois", key, link.get_text(),
                               f"{base}commonSelectBoardArticle.do?bbsId={board}&nttId={key}", "행정안전부",
                               department=cells[-3] if len(cells) >= 3 else "",
                               posted_date=dates[0] if dates else None))
        return rows
    return add_bodies(collect_pages(load, 8), ".table_detail_area")


def fetch_mss() -> list[dict]:
    base = "https://www.mss.go.kr/site/smba/ex/bbs/"

    def load(page: int) -> list[dict]:
        rows = []
        for tr in get_soup(base + "List.do", {"cbIdx": 310, "pageIndex": page}).select("tbody tr"):
            match = re.search(r"doBbsFView\('310','(\d+)'", tr.get("onclick", ""))
            if not match:
                continue
            info = {clean(dl.dt.get_text()): clean(dl.dd.get_text()) for dl in tr.select("dl") if dl.dt and dl.dd}
            start, end = period(info.get("신청기간"))
            rows.append(notice("mss", match[1], tr.get("title") or tr.select_one("td.subject a").get_text(),
                               f"{base}View.do?cbIdx=310&bcIdx={match[1]}", "중소벤처기업부",
                               department=info.get("담당부서", ""), posted_date=start,
                               start_date=start, end_date=end))
        return rows

    def parse(soup: BeautifulSoup, item: dict) -> None:
        content = soup.select_one("textarea#editContents")  # 본문이 textarea 안에 HTML로 들어 있음
        if content:
            item["body"] = html_to_text(content.get_text())
    return add_bodies(collect_pages(load, 4), None, parse)


# --------------------------------------------------------------------------- 기업마당 (API → 엑셀 목록 → 웹 목록)

BIZINFO = "https://www.bizinfo.go.kr"


def fetch_bizinfo() -> list[dict]:
    key = os.getenv("BIZINFO_API_KEY", "").strip()
    if key:
        try:
            return fetch_bizinfo_api(key)
        except (requests.RequestException, ValueError) as error:
            # 예외 문구에는 인증키가 든 주소가 포함될 수 있어 종류만 남긴다.
            print(f"    기업마당 API 실패({type(error).__name__}) → 엑셀 목록으로 대체")
    try:
        items = fetch_bizinfo_excel()
    except (requests.RequestException, ValueError) as error:
        print(f"    기업마당 엑셀 실패({type(error).__name__}) → 웹 목록으로 대체")
        items = fetch_bizinfo_web()

    # 본문까지 모두 읽으면 100번이 넘어 접속이 막힌다. 최근 공고, 이미 고른 공고, 제목만으로 맞는 공고만 읽는다.
    recent = (TODAY - timedelta(days=BIZINFO_BODY_DAYS)).isoformat()
    selected = selected_ids()

    def wanted(item: dict) -> bool:
        return (item["posted_date"] or "9999") >= recent or item["id"] in selected or process(item)[0] is not None

    def parse(soup: BeautifulSoup, item: dict) -> None:
        """엑셀은 '예산 소진시까지'도 12월 31일로 적으므로 상세 페이지의 신청기간으로 바로잡는다."""
        for label in soup.select("span.s_title"):
            if clean(label.get_text()) == "신청기간":
                text = clean(label.parent.get_text()).removeprefix("신청기간").strip()
                start, end = period(text)
                if end:
                    item.update(start_date=start, end_date=end, ongoing=False)
                elif text:
                    item.update(start_date=start, end_date=None, ongoing="추후" not in text)
                return
    return add_bodies(items, ".view_cont", parse, wanted)


def selected_ids() -> set[str]:
    """지금 대시보드에 올라 있는 공고. 본문을 다시 읽지 않으면 정보 부족으로 빠질 수 있다."""
    try:
        data = json.loads((ROOT / "data" / "notices.json").read_text(encoding="utf-8"))
        return {item["id"] for item in data["notices"]}
    except (OSError, ValueError, KeyError):
        return set()


def fetch_bizinfo_api(key: str) -> list[dict]:
    payload = request(f"{BIZINFO}/uss/rss/bizinfoApi.do",
                      {"crtfcKey": key, "dataType": "json", "searchCnt": 0}).json()
    rows = payload.get("jsonArray") if isinstance(payload, dict) else payload
    if isinstance(rows, dict):
        rows = rows.get("item")
    if not rows:
        raise ValueError("응답에 공고가 없음")
    items = []
    for row in rows:
        pid = row.get("pblancId") or row.get("seq")
        if not pid:
            continue
        start, end = period(row.get("reqstBeginEndDe") or row.get("reqstDt"))
        parts = [html_to_text(row.get("bsnsSumryCn") or row.get("description"))]
        for label, field in (("지원대상", "trgetNm"), ("신청방법", "reqstMthPapersCn"), ("문의처", "refrncNm")):
            if row.get(field):
                parts.append(f"{label}: {clean(html_to_text(row[field]))}")
        items.append(notice(
            "bizinfo", pid, row.get("pblancNm") or row.get("title", ""),
            f"{BIZINFO}/sii/siia/selectSIIA200Detail.do?pblancId={pid}",
            row.get("jrsdInsttNm") or row.get("author", ""), department=clean(row.get("excInsttNm")),
            posted_date=(find_dates(row.get("creatPnttm") or row.get("pubDate")) or [None])[0],
            start_date=start, end_date=end, body="\n".join(parts)[:BODY_LIMIT],
            ongoing=is_ongoing(row.get("reqstBeginEndDe") or row.get("reqstDt")),
            files=[{"name": row[name], "url": row[path]}
                   for name, path in (("printFileNm", "printFlpthNm"), ("fileNm", "flpthNm"))
                   if row.get(name) and str(row.get(path)).startswith("https://")]))
    items = [item for item in items if is_recent(item)]
    for item in items:
        add_attachments(item)
    return items


def read_xlsx(data: bytes) -> list[dict]:
    """첫 줄이 제목인 엑셀 첫 시트를 {열 제목: 값} 목록으로 읽는다. 셀에 글자가 바로 들어 있는 형식만 다룬다."""
    space = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    try:
        sheet = ElementTree.fromstring(zipfile.ZipFile(io.BytesIO(data)).read("xl/worksheets/sheet1.xml"))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError):
        raise ValueError("엑셀 파일을 읽지 못함") from None
    rows = [{re.sub(r"\d", "", cell.get("r", "")): "".join(cell.itertext()) for cell in row.iter(f"{space}c")}
            for row in sheet.iter(f"{space}row")]
    header = rows[0] if rows else {}
    return [{name: clean(row.get(column)) for column, name in header.items()} for row in rows[1:]]


def fetch_bizinfo_excel() -> list[dict]:
    """목록 화면의 '엑셀 다운로드'. 접수 중인 공고 전체를 한 번에 받아, 접속이 막힐 만큼 여러 번 요청하지 않는다."""
    items = []
    for row in read_xlsx(request(f"{BIZINFO}/sii/siia/selectSIIA200ExcelDownload.do", {"schEndAt": "N"}).content):
        pid = re.search(r"pblancId=(\w+)", row.get("공고상세URL", ""))
        if not pid or not row.get("공고명"):
            continue
        dates = [(find_dates(row.get(name)) or [None])[0] for name in ("신청시작일자", "신청종료일자", "등록일자")]
        items.append(notice("bizinfo", pid[1], row["공고명"],
                            f"{BIZINFO}/sii/siia/selectSIIA200Detail.do?pblancId={pid[1]}",
                            row.get("소관부처", ""), department=row.get("사업수행기관", ""), posted_date=dates[2],
                            start_date=dates[0], end_date=dates[1],
                            ongoing=not dates[1]))  # 접수 중인 공고만 받으므로 마감일이 없으면 상시·소진시까지다
    if not items:
        raise ValueError("엑셀 목록에 공고가 없음")
    return items


def fetch_bizinfo_web() -> list[dict]:
    def load(page: int) -> list[dict]:
        rows = []
        soup = get_soup(f"{BIZINFO}/sii/siia/selectSIIA200View.do", {"schEndAt": "N", "cpage": page})
        for tr in soup.select("tbody tr"):
            link = tr.select_one("a[href*='pblancId=']")
            cells = [clean(td.get_text()) for td in tr.find_all("td")]
            if not link or len(cells) < 7:
                continue
            pid = re.search(r"pblancId=(\w+)", link["href"])[1]
            start, end = period(cells[3])
            rows.append(notice("bizinfo", pid, link.get_text(),
                               f"{BIZINFO}/sii/siia/selectSIIA200Detail.do?pblancId={pid}",
                               cells[4], department=cells[5], posted_date=(find_dates(cells[6]) or [None])[0],
                               start_date=start, end_date=end, ongoing=is_ongoing(cells[3])))
        # 마지막 쪽을 지나면 안내 문구가 나온다. 문구도 공고도 없으면 목록의 끝이 아니라 오류 화면이다.
        if not rows and "등록된 게시물이 없습니다" not in soup.get_text():
            raise requests.RequestException("기업마당 목록이 비정상")
        return rows
    return collect_pages(load, 120, open_only=True)


# --------------------------------------------------------------------------- 공공데이터포털 (보조금24)

def fetch_gov24() -> list[dict]:
    """행정안전부 '대한민국 공공서비스(혜택) 정보' API 중 법인·시설·단체 대상 서비스."""
    key = os.environ["DATA_GO_KR_API_KEY"].strip()
    items: list[dict] = []
    for page in range(1, 11):
        try:
            payload = request("https://api.odcloud.kr/api/gov24/v3/serviceList", {
                "serviceKey": requests.utils.unquote(key), "page": page, "perPage": 500,
                "returnType": "JSON", "cond[사용자구분::LIKE]": "법인"}).json()
        except requests.RequestException as error:
            status = getattr(error.response, "status_code", "연결 오류")
            raise RuntimeError(f"공공데이터포털 API 호출 실패 ({status})") from None  # 주소 속 인증키 노출 방지
        for row in payload.get("data", []):
            start, end = period(row.get("신청기한"))
            body = "\n".join(f"{name}: {html_to_text(row[name])}" for name in
                             ("서비스목적요약", "지원대상", "선정기준", "지원내용", "신청방법", "신청기한", "전화문의")
                             if row.get(name))
            items.append(notice(
                "gov24", row["서비스ID"], row["서비스명"],
                row.get("상세조회URL") or f"https://www.gov.kr/portal/rcvfvrSvc/dtlEx/{row['서비스ID']}",
                row.get("소관기관명", ""), department=row.get("부서명") or "",
                posted_date=(find_dates(row.get("수정일시")) or [None])[0],
                start_date=start, end_date=end, ongoing=not end, body=body[:BODY_LIMIT]))
        if page * 500 >= payload.get("totalCount", 0):
            break
    # 보조금24는 상시 서비스 목록이라 수정일이 오래돼도 유효하다. 마감일이 지난 것만 뺀다.
    return [item for item in items if not item["end_date"] or item["end_date"] >= TODAY.isoformat()]


# --------------------------------------------------------------------------- 실행

SOURCES = {
    "mungyeong_gosi": ("문경시청 고시·공고", fetch_mungyeong_gosi),
    "mungyeong_news": ("문경시청 새소식(농업기술센터 포함)", fetch_mungyeong_news),
    "gyeongbuk_gosi": ("경상북도청 고시·공고", fetch_gyeongbuk_gosi),
    "gbfood": ("경북 농촌융복합산업(유통교육진흥원)", fetch_gbfood),
    "gepa": ("경북경제진흥원", fetch_gepa),
    "mafra": ("농림축산식품부", fetch_mafra),
    "welchon": ("한국농어촌공사 웰촌", fetch_welchon),
    "mcst": ("문화체육관광부", fetch_mcst),
    "touraz": ("한국관광공사 투어라즈", fetch_touraz),
    "mois": ("행정안전부", fetch_mois),
    "mss": ("중소벤처기업부", fetch_mss),
    "bizinfo": ("기업마당", fetch_bizinfo),
    "gov24": ("보조금24(공공데이터포털)", fetch_gov24),
}


def describe_error(error: Exception) -> str:
    """화면에 보일 실패 이유. 주소에 인증키가 있을 수 있어 예외 문구는 쓰지 않는다."""
    if not isinstance(error, requests.RequestException):
        return str(error)[:120]
    if error.response is not None:
        return f"접속 실패 (HTTP {error.response.status_code})"
    return f"접속 실패 ({type(error).__name__})"


def run_source(fetch) -> tuple[list[dict], str | None]:
    """한 기관을 별도 스레드에서 수집해 (공고, 다 읽지 못한 이유)를 돌려준다. 네트워크든 파일 해석이든 멈춰 버리면 기다리지 않고 포기한다."""
    global deadline
    deadline = time.monotonic() + SOURCE_SECONDS
    result: dict = {}

    def work() -> None:
        try:
            result["rows"] = fetch()
            result["partial"] = getattr(progress, "partial", None)
        except Exception as error:
            result["error"] = error

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(SOURCE_SECONDS + HANG_SECONDS)
    if worker.is_alive():
        raise RuntimeError("응답이 멈춰 수집을 중단함")
    if "error" in result:
        raise result["error"]
    return result["rows"], result["partial"]


def save_raw(statuses: list[dict], notices: list[dict], only: bool) -> None:
    RAW_PATH.parent.mkdir(exist_ok=True)
    RAW_PATH.write_text(json.dumps({
        "fetched_at": datetime.now(KST).isoformat(timespec="seconds"),
        "only": only, "sources": statuses, "notices": notices}, ensure_ascii=False, indent=1), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", help="쉼표로 구분한 출처 코드만 수집")
    selected = parser.parse_args().only
    names = selected.split(",") if selected else list(SOURCES)

    notices: list[dict] = []
    # 중간에 강제로 중단돼도 끝난 기관의 결과는 쓸 수 있도록, 기관마다 저장하고 남은 기관은 실패로 적어 둔다.
    statuses = [{"id": name, "name": SOURCES[name][0], "status": "error", "count": 0,
                 "message": "시간 부족으로 수집하지 못함"} for name in names]
    for position, name in enumerate(names):
        label, fetch = SOURCES[name]
        started = time.monotonic()
        if name == "gov24" and not os.getenv("DATA_GO_KR_API_KEY", "").strip():
            statuses[position].update(status="skipped", message="API 키 미설정")
            save_raw(statuses, notices, bool(selected))
            print(f"- {label}: 건너뜀 (DATA_GO_KR_API_KEY 미설정)")
            continue
        try:
            rows, partial = run_source(fetch)
            # 정상 게시판이 0건인 경우는 거의 없다. 사이트 개편으로 해석에 실패한 것으로 본다.
            if not rows and name not in ("gbfood", "gepa", "welchon"):
                raise RuntimeError("공고를 한 건도 읽지 못함 (사이트 구조 변경 가능성)")
            notices.extend(rows)
            statuses[position].update(status="partial" if partial else "ok", count=len(rows), message=partial or "")
            print(f"- {label}: {len(rows)}건{f' (일부만: {partial})' if partial else ''} ({time.monotonic() - started:.0f}초)")
        except Exception as error:  # 한 기관의 장애가 전체 갱신을 막지 않도록 출처 단위로 격리
            message = describe_error(error)
            statuses[position].update(message=message)
            print(f"- {label}: 실패 - {type(error).__name__}: {message} ({time.monotonic() - started:.0f}초)")
        save_raw(statuses, notices, bool(selected))

    print(f"원본 {len(notices)}건 저장: {RAW_PATH}")
    if not any(status["status"] in ("ok", "partial") for status in statuses):
        print("모든 출처 수집에 실패했습니다.")
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    code = main()
    sys.stdout.flush()
    os._exit(code)  # 멈춘 스레드가 남아 있어도 바로 끝낸다
