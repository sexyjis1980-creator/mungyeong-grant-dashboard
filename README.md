# 문경큰사람마을 지원사업·공모전 대시보드

정부·경상북도·문경시 공고 중 농촌체험휴양마을이 신청할 만한 것만 매일 골라 보여 주는 웹페이지입니다.
서버 없이 GitHub Actions(수집)와 GitHub Pages(화면)로 동작합니다.

## 1. GitHub에 올려 자동 갱신하기

1. [github.com](https://github.com)에 가입하고 로그인합니다.
2. 오른쪽 위 **+ → New repository**에서 이름을 `mungyeong-grant-dashboard`로 하고 **Public**을 골라 만듭니다.
   무료 계정의 GitHub Pages는 공개 저장소에서만 쓸 수 있습니다.
3. 새 저장소 화면의 **uploading an existing file**을 누르고, 이 폴더 **안의** 파일과 폴더를 모두 끌어다 놓은 뒤 **Commit changes**를 누릅니다.
   - `.github` 폴더가 꼭 들어가야 합니다.
   - `.env`와 `data/raw_notices.json`은 올리지 마세요.
4. **Settings → Pages → Build and deployment → Source**를 **GitHub Actions**로 바꿉니다.
5. **Settings → Actions → General → Workflow permissions**를 **Read and write permissions**로 저장합니다.
6. **Actions → 공고 자동 갱신 → Run workflow**를 누릅니다. 끝나면 `https://<아이디>.github.io/mungyeong-grant-dashboard/`에서 열립니다.

3번 직후의 첫 실행은 4번 설정 전이라 실패로 표시될 수 있습니다. 6번에서 다시 실행하면 됩니다.

이후 매일 오전 8시(한국시간)에 실행됩니다. GitHub 사정에 따라 수십 분 늦을 수 있습니다.

### 첫 실행 후 꼭 확인할 것

GitHub 서버는 해외에 있어 일부 공공기관 사이트가 접속을 막을 수 있습니다.
화면 아래 **수집 출처 상태**에서 실패한 기관이 있는지 보세요. 실패해도 그 기관의 기존 공고는 마감 전까지 남습니다.
경상북도청·농식품부·문체부·행안부·중기부·기업마당은 GitHub에서 접속이 막히는 날이 많아 아래처럼 마을 PC에서도 수집합니다.

### 마을 PC에서 함께 수집하기

매일 오전 8시 50분에 이 PC가 위 6곳을 수집해 저장소의 `data/notices.json`에 합칩니다. PC가 꺼져 있었으면 켠 뒤에 실행됩니다.

1. GitHub에서 이 저장소의 **Contents: Read and write** 권한만 있는 열쇠(Fine-grained personal access token)를 만들어 복사합니다.
2. `pc` 폴더의 **1_연결하기**를 두 번 누릅니다. 열쇠는 `사용자 폴더\.mungyeong-grant`에 암호화해 저장되고 작업이 등록됩니다.

- 열쇠가 만료되면 새로 만들어 2번만 다시 하면 됩니다.
- 실행 기록은 `사용자 폴더\.mungyeong-grant\log.txt`에 있습니다.
- 그만두려면 Windows **작업 스케줄러**에서 **문경큰사람마을 공고 수집**을 삭제하고, GitHub에서 열쇠를 지웁니다.
- 이 폴더를 옮기면 **1_연결하기**를 다시 실행해야 합니다.

## 2. API 키 (선택)

키가 없어도 12개 출처를 수집합니다. 키를 넣으면 다음이 더해집니다.

| 이름 | 효과 | 발급 |
|---|---|---|
| `DATA_GO_KR_API_KEY` | 보조금24의 법인·단체 대상 지원 서비스 추가 | [공공데이터포털](https://www.data.go.kr/data/15113968/openapi.do)에서 **활용신청** → 마이페이지의 일반 인증키 |
| `BIZINFO_API_KEY` | 기업마당 공고를 웹 목록 대신 공식 API로 수집 | [기업마당 API](https://www.bizinfo.go.kr/apiDetail.do?id=bizinfoApi)에서 **사용신청** |

GitHub에는 **Settings → Secrets and variables → Actions → New repository secret**에서 위 이름 그대로 등록합니다.
파일에 직접 적어 올리면 누구나 볼 수 있습니다.

## 3. 내 컴퓨터에서 실행하기

Python 3.12 이상이 필요합니다. 이 폴더에서 PowerShell을 열고 차례로 실행합니다.

```powershell
py -m pip install -r requirements.txt
py scripts/fetch_notices.py
py scripts/filter_and_score.py
```

### 내 컴퓨터에서 보기

`index.html`을 두 번 눌러 열면 브라우저가 데이터 파일을 막습니다. 아래 명령을 실행하고 <http://localhost:8000>을 여세요.

```powershell
py -m http.server 8000 --bind 127.0.0.1
```

API 키는 `.env.example`을 `.env`로 복사해 채웁니다.
`py scripts/generate_sample_data.py --force`는 화면 확인용 가상 공고로 바꿉니다. 이후 실제 수집을 다시 하면 샘플은 사라집니다.

## 4. 적합도 점수

| 항목 | 배점 |
|---|---|
| 관할 | 문경시 40 · 경상북도 25 · 중앙부처/전국 15 |
| 수요 키워드(5개 분야) | 최대 40. 제목의 핵심어가 가장 크고 본문의 일반어가 가장 작음 |
| 신청 자격 | 체험휴양마을 명시 20 · 마을 공동체 15 · 영농조합법인 등 12 · 단체 8 · 농촌/관광 일반 5 |
| 감점 | 기업 대상 -15 · 연령 제한이 있는 개인 대상 -20 |

- **제외:** 융자·대출, 소상공인 전용, 제조·IT·R&D, 수출, 개인 창업, 청년 개인, 다른 시·도와 시·군 전용, 채용·입찰·결과 발표 등 행정 공고.
  본문에 체험휴양마을이 신청 대상으로 나오면 제목에 이런 업종이 있어도 살립니다.
- **35점 미만**은 싣지 않습니다. 이 값과 키워드는 `scripts/filter_and_score.py` 위쪽의 **조정 가능한 기준**에서 바꿉니다.
- 마감된 공고는 30일, 마감일을 알 수 없는 공고는 게시 후 30일까지 보여 줍니다.

점수는 낱말로 계산한 참고값이므로 신청 전에 원문을 확인하세요.

### 첨부 공고문 읽기

1차 선별을 통과한 공고는 첨부된 hwpx·hwp·PDF 공고문을 최대 2개까지 읽어, 게시글 본문에 없는 마감일·신청 자격·지원금액을 채웁니다.
신청서 같은 양식 파일은 건너뜁니다. 첨부에서 찾은 마감일에는 화면에 **첨부 공고문 기준**이라고 표시합니다.

다음은 읽지 못해 **마감일 확인**으로 남을 수 있습니다.

- 글자가 아닌 그림으로 된 PDF(스캔본·포스터), 암호나 배포용으로 잠긴 한글 파일, 15MB가 넘는 파일
- 경북경제진흥원의 첨부파일

## 5. 알아둘 점

- 관심·진행상태·메모는 **사용한 브라우저에만** 저장됩니다. 다른 컴퓨터와 공유되지 않고, 방문 기록을 지우면 함께 지워집니다.
- 기관이 홈페이지를 개편하면 그 출처가 실패로 표시됩니다. `scripts/fetch_notices.py`의 해당 함수를 고쳐야 합니다.
- 문경시청 서버가 중간 인증서를 보내지 않아 `scripts/certs`에 공인 인증서를 함께 두었습니다.
  시청이 인증서 발급 기관을 바꾸면(현재 인증서는 2027년 3월 만료) 이 파일도 바꿔야 할 수 있습니다.
- **Netlify**를 쓰려면 저장소를 연결하고 빌드 명령은 비운 채 Publish directory를 `.`로 두세요. 수집은 계속 GitHub Actions가 하며,
  이때는 워크플로의 `환경(environment)`과 `configure-pages` 이하 배포 단계를 지우면 됩니다.
