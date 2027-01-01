"""GitHub에서 접속이 자주 막히는 기관을 이 PC에서 수집해 대시보드(data/notices.json)에 합친다.

Windows 작업 스케줄러가 매일 실행한다. GitHub 열쇠 저장과 작업 등록은 '1_연결하기.cmd'(setup.ps1)가 한다.

    python pc/pc_collect.py             # 수집해서 올리기
    python pc/pc_collect.py --dry-run   # 수집과 선별만 하고 올리지 않기
"""

from __future__ import annotations

import base64
import ctypes
import json
import subprocess
import sys
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from filter_and_score import KST, OUT_PATH, RAW_PATH, build  # noqa: E402

REPO = "sexyjis1980-creator/mungyeong-grant-dashboard"
API = f"https://api.github.com/repos/{REPO}/contents/data/notices.json"
SOURCES = "gyeongbuk_gosi,mafra,mcst,mois,mss,bizinfo"
HOME = Path.home() / ".mungyeong-grant"   # 저장소 폴더 밖에 두어 열쇠가 실수로 올라가지 않게 한다
TOKEN_PATH = HOME / "token.txt"
LOG_PATH = HOME / "log.txt"
NETWORK_WAIT = 10 * 60   # PC를 막 켰을 때 인터넷이 연결되기를 기다리는 최대 시간(초)
COLLECT_LIMIT = 45 * 60


def log(text: str) -> None:
    HOME.mkdir(exist_ok=True)
    old = LOG_PATH.read_text(encoding="utf-8").splitlines()[-400:] if LOG_PATH.exists() else []
    lines = [f"{datetime.now(KST):%Y-%m-%d %H:%M:%S} {line}" for line in text.splitlines() if line.strip()]
    LOG_PATH.write_text("\n".join(old + lines) + "\n", encoding="utf-8")
    if sys.stdout:
        print("\n".join(lines), flush=True)


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def read_token() -> str:
    """연결하기가 ConvertFrom-SecureString으로 저장한 열쇠를 푼다. 같은 Windows 계정에서만 풀린다."""
    if not TOKEN_PATH.exists():
        raise RuntimeError("GitHub 연결이 없습니다. '1_연결하기'를 먼저 실행하세요.")
    raw = bytes.fromhex(TOKEN_PATH.read_text(encoding="ascii").strip())
    source, target = Blob(len(raw), ctypes.create_string_buffer(raw, len(raw))), Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(source), None, None, None, None, 0,
                                                    ctypes.byref(target)):
        raise RuntimeError("저장된 GitHub 열쇠를 풀지 못했습니다. '1_연결하기'를 다시 실행하세요.")
    try:
        return ctypes.string_at(target.data, target.size).decode("utf-16-le")
    finally:
        ctypes.windll.kernel32.LocalFree(target.data)


def call(method: str, token: str, **options) -> requests.Response:
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return requests.request(method, API, headers=headers, timeout=(10, 60), **options)


def download(token: str) -> tuple[dict, str]:
    response = call("GET", token, params={"ref": "main"})
    if response.status_code == 401:
        raise RuntimeError("GitHub 열쇠가 만료되었거나 지워졌습니다. '1_연결하기'를 다시 실행하세요.")
    response.raise_for_status()
    payload = response.json()
    return json.loads(base64.b64decode(payload["content"])), payload["sha"]


def wait_for_network(token: str) -> tuple[dict, str]:
    limit = time.monotonic() + NETWORK_WAIT
    while True:
        try:
            return download(token)
        except requests.ConnectionError:
            if time.monotonic() > limit:
                raise
            time.sleep(30)


def to_text(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1) + "\n"


def collect() -> dict:
    """수집은 별도 프로세스로 실행한다. 멈추더라도 제한 시간에 끝내고 그때까지 저장된 결과를 쓴다."""
    RAW_PATH.unlink(missing_ok=True)
    python = Path(sys.executable).with_name("python.exe")
    command = [str(python), "-X", "utf8", str(ROOT / "scripts" / "fetch_notices.py"), "--only", SOURCES]
    try:
        done = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=COLLECT_LIMIT, creationflags=subprocess.CREATE_NO_WINDOW)
        log(done.stdout.decode("utf-8", "replace"))
    except subprocess.TimeoutExpired:
        log("수집 제한 시간을 넘겨 그때까지의 결과만 사용")
    if not RAW_PATH.exists():
        raise RuntimeError("수집 결과가 없음")
    raw = json.loads(RAW_PATH.read_text(encoding="utf-8"))
    if not any(row["status"] in ("ok", "partial") for row in raw["sources"]):
        raise RuntimeError("모든 기관에 접속하지 못해 올리지 않음")
    return raw


def publish(raw: dict, token: str, dry_run: bool) -> None:
    for attempt in range(5):
        # 그사이 GitHub의 자동 수집이 새 파일을 올렸을 수 있어, 매번 최신본을 받아 합친다.
        current, sha = download(token)
        result, _ = build(raw, current, datetime.now(KST).date())
        text = to_text(result)
        OUT_PATH.write_text(text, encoding="utf-8", newline="\n")
        if dry_run:
            log(f"시험 실행: 올리지 않음 (선별 {len(result['notices'])}건)")
            return
        person = {"name": "PC 수집", "email": f"{REPO.split('/')[0]}@users.noreply.github.com"}
        response = call("PUT", token, json={
            "message": f"PC에서 공고 데이터 갱신 {datetime.now(KST):%Y-%m-%d}", "branch": "main", "sha": sha,
            "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
            "author": person, "committer": person})
        if response.ok:
            log(f"올리기 완료 (선별 {len(result['notices'])}건)")
            return
        if response.status_code in (401, 403, 404):
            raise RuntimeError(f"GitHub에 올릴 권한이 없습니다 (HTTP {response.status_code}). '1_연결하기'를 다시 실행하세요.")
        log(f"올리기 재시도 (HTTP {response.status_code})")
        time.sleep(10 * (attempt + 1))
    raise RuntimeError("여러 번 시도했지만 올리지 못함")


def main() -> int:
    dry_run = "--dry-run" in sys.argv
    try:
        log("===== 시작" + (" (시험)" if dry_run else ""))
        token = "" if dry_run else read_token()
        current, _ = wait_for_network(token)
        OUT_PATH.write_text(to_text(current), encoding="utf-8", newline="\n")  # 이미 고른 공고를 알아야 본문을 다시 읽는다
        publish(collect(), token, dry_run)
        return 0
    except Exception as error:  # 창 없이 실행되므로 이유를 기록에 남긴다
        # requests 예외에도 열쇠는 들어가지 않는다(헤더로만 보냄).
        log(f"실패: {type(error).__name__}: {error}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
