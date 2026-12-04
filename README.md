# MYSC 지출결의 도우미

카드값 지출결의를 Claude와 대화하면서 처리합니다. 현대카드 명세서 PDF를 주면 그룹웨어에서 본인 카드 내역을 불러와 한 건씩 대조하고, 적요·용도·프로젝트를 물어본 뒤 전자결재에 **임시보관**까지 해둡니다.

**결재를 대신 올리지는 않습니다.** 임시보관까지만 하고 멈추므로, 마지막에 본인이 그룹웨어에서 확인하고 직접 상신하시면 됩니다.

## 설치 (개발자가 아니어도 됩니다)

**1. Claude Code가 설치되어 있어야 합니다.** 아직 없다면 AXR팀에 문의해주세요.

**2. 터미널을 엽니다.** `command`+`스페이스`를 누르고 `터미널`이라고 입력한 뒤 엔터를 누르면 열립니다.

**3. 아래 한 줄을 복사해서 터미널에 붙여넣고 엔터를 누릅니다.**

```sh
git clone https://github.com/merryAI-dev/jichool.git ~/.claude/skills/jichool
```

**4. Claude Code를 새로 시작하고 이렇게 말하면 됩니다.**

> 지출결의 해줘

끝입니다. 나머지 준비(PDF 도구 설치, 그룹웨어 연결, 카드 프로필)는 **Claude가 한 단계씩 안내**합니다. 이 문서 아래쪽 명령들을 직접 외우거나 입력할 필요는 없습니다.

막히면 AXR팀에 문의해주세요. 업데이트는 `cd ~/.claude/skills/jichool && git pull` 입니다.

---

## 아래부터는 기술 문서입니다

정상 로그인한 본인 계정으로 카드·원본 영수증을 조회하고, 현대카드 PDF 명세서와 대조한 뒤 전자결재에 임시보관합니다. CLI는 Python 표준 라이브러리에 PDF 읽기용 `pypdfium2`(전문가 활용비는 사진 변환용 `Pillow`)만 더해 씁니다. 두 패키지 모두 macOS·Windows·Linux용 완성본이 있어 빌드가 없습니다. 그룹웨어 API를 직접 호출합니다. 외부 AI API·웹 서버·브라우저 자동화는 사용하지 않습니다.

Claude가 따르는 진행 절차는 같은 폴더의 `SKILL.md`에 있고, 흐름별 세부 절차는 `ONBOARDING.md`(설치·연결)·`TAXINVOICE.md`(세금계산서)·`EXPERTFEE.md`(전문가 활용비)·`PREPAID.md`(선급비용 상계)·`TONGJANG.md`(통장내역)·`EVIDENCE.md`(증빙 폴더링)로 나눠 필요할 때만 읽습니다. 스킬은 아래 명령과 JSON 응답을 호출할 뿐 새로운 API 연동을 추가하지 않습니다.

## 처음 한 번: 설치와 정상 로그인

이 폴더의 `.py` 파일을 함께 보관합니다. 필요한 것은 **uv 하나**입니다. uv가 맞는 Python(3.10 이상)과 PDF 패키지를 처음 실행할 때 알아서 받아 둡니다(수 초). Homebrew·Poppler·WSL·가상환경 설정은 필요 없습니다.

```sh
# macOS
curl -LsSf https://astral.sh/uv/install.sh | sh
```

```powershell
# Windows (PowerShell, 관리자 권한 불필요)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

설치 후 터미널을 새로 열고 `uv --version`으로 확인합니다. 이후 모든 명령은 `python3 …` 대신 `uv run …`으로 실행합니다. 각 스크립트 첫머리(`# /// script`)에 필요한 Python 버전과 패키지가 적혀 있어 uv가 그대로 맞춥니다.

그룹웨어 연결용 창과 원천세 계산표 PDF에는 Chrome을 쓰고, 없으면 Edge(Windows 기본 설치)를 씁니다.

1. 사용자가 브라우저에서 `https://gw.mysc.co.kr`에 평소 방식으로 로그인합니다. SSO·추가 인증도 직접 완료합니다. 이미 로그인돼 있으면 그대로 씁니다.
2. 그 그룹웨어 탭에서 개발자 도구 Console(macOS `option`+`command`+`J`, Windows `Ctrl`+`Shift`+`J`)을 열고 아래 한 줄을 실행합니다. 그룹웨어 화면은 현재 세션(`auth_a_token`, `hash_key`, `ucUserInfo`, `erpUserInfo`)을 `sessionStorage.userInfo`에 보관하고 모든 요청을 이 값으로 서명하므로, 항상 화면이 쓰는 최신 세션이 복사됩니다. 값은 화면에 출력되지 않고 클립보드로만 갑니다.

   ```js
   copy(sessionStorage.userInfo ?? ''); sessionStorage.userInfo ? '복사 완료' : '로그인 정보 없음'
   ```

   Chrome이 처음 붙여넣기를 막으면 `allow pasting`을 직접 입력한 뒤 다시 붙여넣습니다.
3. 인증정보를 채팅, 코드, 명령행 인수에 붙여 넣지 않습니다.
4. 아래 명령을 실행합니다. 세션 객체 자체(`sessionStorage.userInfo`)와 `resultData.sessionInfo`로 감싼 로그인 응답을 모두 받습니다.

```sh
uv run expense.py auth --clipboard
uv run expense.py auth --status
```

CLI는 정상 세션의 유효성을 확인한 뒤 `~/.config/mysc-expense/session.json`(Windows는 `%USERPROFILE%\.config\mysc-expense\session.json`)에 권한 600으로 저장합니다. 복사한 내용이 바뀌지 않았으면 클립보드도 비웁니다. macOS·Windows는 클립보드를 쓰고, Linux는 숨김 입력인 `uv run expense.py auth` 또는 신뢰할 수 있는 로컬 입력의 `auth --stdin`을 사용합니다.

`auth --status`는 인증 성공 여부와 사원·부서만 출력합니다. 만료·로그아웃·권한 오류가 나오면 정상 로그인 후 다시 가져옵니다. 자동 로그인이나 별도의 토큰 발급 서버는 구현하지 않았습니다. 원본 키를 코드에 넣지 말고, 노출한 세션은 로그아웃 등으로 폐기 후 다시 로그인합니다. `.env`·세션·개인 프로필을 커밋하지 않습니다.

## 개인 프로필

```sh
uv run expense.py profile \
  --card '그룹웨어에 표시되는 정확한 카드 이름' \
  --project '본인 기본 프로젝트 코드' \
  --out .expense-state/me.profile.json
```

프로필은 회사·사원에 귀속됩니다. 사원·부서는 로그인 정보로 조회하고, 회계처리일은 사용월 말일, 지급요청일은 작성일의 한국 날짜로 확정합니다. 다시 읽거나 재개한다고 날짜를 갱신하지 않습니다. 기본 프로젝트는 승인 이력으로 채우지 못한 경우에만 제안하며, 과거 프로젝트 선택이 엇갈리면 다시 질문합니다.

처음 만든 프로필에는 영구 적요 규칙이 없습니다. 매달 다른 적요·용도·프로젝트를 과거 한 번의 선택으로 고정하지 않습니다.

다른 사용자도 본인 계정으로 로그인하고 자기 카드·프로젝트의 프로필을 만들면 같은 명령을 사용합니다. 승인 이력은 본인·같은 회사·선택 카드로 한정합니다. 같은 카드를 썼더라도 다른 사원의 분류를 개인 규칙처럼 적용하지 않습니다.

## 매달: PDF와 사용월로 초안 만들기

```sh
uv run expense.py prepare \
  --month 2026-09 \
  --pdf '/실제/경로/현대카드.pdf' \
  --profile .expense-state/me.profile.json \
  --out .expense-state/september.plan.json

uv run expense.py inspect .expense-state/september.plan.json
```

`prepare`는 카드·영수증·최근 183일 승인 이력·현재 프로젝트/용도 목록을 조회합니다. 명세서 열 제목을 찾아 날짜·가맹점·원화 청구액·통화를 추출하고, PDF의 총 건수·총액과 독립적으로 대조합니다. 검토 JSON과 `.review.html`을 권한 600으로 생성합니다. 이미 처리한 거래는 본인 저장 기록과 실제 문서 상태로 확인합니다.

명세서에 승인번호가 없으므로 날짜·가맹점·금액이 한 건으로 연결되는 경우만 자동 대조합니다. 외화는 날짜·가맹점으로 유일하게 연결되고 부가세가 없는 경우 원화 청구액 수정안을 만들며, 원본 승인금액과 영수증 식별자는 보존합니다. 같은 날짜의 비슷한 거래나 다른 가맹점 표기는 질문으로 남깁니다. 명세서 밖 취소 거래는 자동 제외하지 않습니다.

## 모호하면 적극적으로 질문

외부 모델을 호출하지 않으므로 CLI에 `temperature` 설정은 없습니다. 확인 기준을 코드가 적용합니다.

- 승인 이력이 없거나 참고할 승인 문서가 한 건뿐이면 확인합니다.
- 과거 적요·용도·프로젝트·거래처 코드가 다르면 여러 선택지와 승인 문서 수를 보여줍니다. 단순 다수결로 선택하지 않습니다.
- 과거 문서가 두 건 이상이고 값이 모두 일치하면 제안할 수 있습니다. 업무 목적이 매번 같은지 판단할 근거가 부족하면 스킬에서도 추가 질문합니다.
- 과거 적요에 야근·출장·회의·접대·회식이 들어가면 `purpose_review`를 남겨 이번 목적을 검토하도록 합니다. 예를 들어 카카오모빌리티의 과거 적요가 ‘야근 택시비’여도 가맹점과 늦은 결제 시각만으로 이번 야근 귀가를 확정하지 않습니다.
- 현재 유효성을 확인하지 않은 거래처 코드는 자동으로 입력하지 않습니다. 필수 코드와 계좌 정보는 별도 확인이 필요합니다.
- 완전일치 이력 조회는 사업자등록번호(`regNb`)가 없는 행을 건너뜁니다. 해외 결제(AWS·Fly.io 등)는 사업자번호가 없어 **실제 승인 이력이 있어도 0건으로 나옵니다.** 0건을 기록 없음으로 단정하지 말고 `--query`로 다시 찾으십시오.
- PDF 거래 연결과 사용자 확인이 끝나지 않으면 `draft`가 저장을 막습니다.

`inspect`의 JSON은 `count`, `total`, `statementCount`, `statementTotal`, `alreadySaved`, `questions`를 반환합니다. 질문에는 종류(`kind`), 행 번호(`row`), 대상 필드(`field`), 설명(`message`), 과거 선택지(`options`), 연결 후보(`candidateRows`)가 들어갑니다. 행 번호는 1부터 시작합니다. `count/total`은 현재 검토안의 포함 행이며, `statementCount/statementTotal`은 명세서 목표입니다. 저장 가능 여부는 `questions`가 비어 있는지와 `check` 결과로 판단합니다.

```sh
# 해당 거래의 승인 시각·금액과 같은 가맹점의 과거 승인 적요·용도·프로젝트
uv run expense.py context .expense-state/september.plan.json --row 1

# 가맹점 이름이 달라도 본인·같은 카드의 관련 승인 이력 검색
uv run expense.py context .expense-state/september.plan.json --row 1 --query 택시
```

`--query`는 사업자등록번호·가맹점명 완전일치를 건너뛰고 가맹점명과 적요를 부분검색합니다. 회사·카드 일치 조건은 그대로 적용됩니다. 실측으로 `Amazon web services`는 0건에서 14건, `FLY.IO`는 0건에서 3건으로 복구됐습니다.

`context`는 가장 최근 승인 이력 12건과 전체 검색 건수를 JSON으로 반환합니다. 외부 모델을 호출하거나 토큰·카드번호를 출력하지 않습니다. 래핑하는 Astra/Opus 등의 모델은 이 근거와 이번 대화의 사용 목적을 함께 검토하고, 의심되는 목적·용도·프로젝트·거래처는 사용자에게 물어봅니다. 과거 패턴을 이번 사실의 증거로 단정하거나 근거 없는 답변을 `edit`로 확정하지 않습니다. 충분한 이번 근거가 있으면 검토 결과를, 부족하면 사용자 답변을 `edit`로 반영합니다. 일회성 검토가 영구 규칙이 되지는 않습니다.

스킬은 관련 질문을 묶어 자연어로 보여주고, 확인받은 내용을 다음 명령으로 반영하면 됩니다. 저장이 안 된 오류를 성공처럼 표현하거나, 합계를 맞추려고 임의 제외하지 않습니다.

```sh
# 이번 건의 검토 결과 또는 사용자 답변을 반영. 같은 값을 지정해도 검토 완료로 기록됨.
uv run expense.py edit .expense-state/september.plan.json --row 1 \
  --set 'description=사용자가 확인한 실제 업무 목적' \
  --set purpose=확인한용도코드 --set project=확인한프로젝트코드 \
  --out .expense-state/september-edited.plan.json

# 모호한 명세서 거래와 카드 원본을 사용자가 확인한 경우
uv run expense.py match .expense-state/september-edited.plan.json \
  --charge p1r3 --row 3 --reason '명세서 가맹점과 원본 영수증 대조 후 사용자 확인' \
  --out .expense-state/september-matched.plan.json

# 이번 명세서에 없는 거래를 제외하기로 확인한 경우
uv run expense.py exclude .expense-state/september-matched.plan.json --row 9 \
  --reason '사용자가 확인한 이번 결의 제외 사유' \
  --out .expense-state/september-reviewed.plan.json

uv run expense.py inspect .expense-state/september-reviewed.plan.json
uv run expense.py review .expense-state/september-reviewed.plan.json \
  --out .expense-state/september-reviewed.review.html
```

각 예시의 행 번호·코드는 실제 검토안에 맞춰 지정합니다. `edit` 지원 항목은 `description`, `purpose`, `project`, `vendor`, `employee`, `department`, `bank`, `account`, `holder`, `vehicle`, `receipt-date`, `pay-date`, `amount`, `vat`입니다. 거래처 이름은 카드 원본을 유지하고 `vendor`는 사용자가 확인한 거래처 코드입니다. 사원·부서·계좌·차량 변경의 실제 저장은 현재 지원 범위를 벗어나면 거절합니다. 실명조회 결과는 입력·복제하지 않습니다.

금액을 직접 수정할 때에는 `--set amount=... --set vat=... --evidence PDF --page ... --reason ...`를 지정합니다. 원본 PDF의 SHA-256과 승인금액 대비 차이를 기록합니다. 제공한 PDF의 총액만 맞추는 것으로 검증을 끝내지 않고 각 행의 연결과 금액을 확인합니다.

## 영구 규칙은 명시적으로 등록

이번 답변을 다음 달에도 적용하기로 사용자가 결정한 경우에만 실행합니다. `edit`, `match`, `exclude`는 프로필을 수정하지 않습니다.

```sh
uv run expense.py rule .expense-state/me.profile.json \
  --merchant '확인한 그룹웨어 가맹점명' \
  --description '앞으로도 적용할 적요' --purpose 확인한용도코드 \
  --project 확인한프로젝트코드 \
  --statement-merchant '명세서에 표시되는 같은 업체의 이름' \
  --out .expense-state/me-updated.profile.json
```

영구 규칙은 본인·선택 카드·정규화된 가맹점에 한정되며 승인 이력보다 우선합니다. 다른 가맹점의 규칙과 충돌하지 않도록 한 가맹점에는 한 규칙을 둡니다. 매번 목적이나 프로젝트가 달라지는 업체는 영구 규칙을 등록하지 않는 편이 맞습니다. 같은 PDF의 저장 작업 기록에는 그 작업의 확인 내용을 보관하지만 다른 PDF로 자동 전파하지 않습니다.

## 검증 후 임시보관

```sh
uv run expense.py check .expense-state/september-reviewed.plan.json
uv run expense.py draft .expense-state/september-reviewed.plan.json
uv run expense.py status --verify
```

`prepare`로 만든 검토안의 PDF는 `draft`에서 자동 첨부합니다. 기존 `preview` 방식의 검토안에는 필요하면 `draft --pdf /경로/근거.pdf`를 사용합니다. 현재 금액 수정 허용 설정, 마감일, 원본 잔액, 프로젝트·용도, 다른 메뉴 반영 여부와 카드 권한을 다시 확인합니다. 본문은 그룹웨어 양식 1211과 원본 영수증 링크로 생성합니다.

저장 후 ERP 필드, 전자결재 임시보관 상태, 본문 영수증 연결, 첨부 PDF 다운로드 SHA-256을 검증합니다. `doc_sts=10` 임시보관만 요청하며 상신·승인·지급은 구현하지 않습니다.

## 중단·재실행

```sh
uv run expense.py status
uv run expense.py resume '/status에 표시된/작업기록.json'
```

작업 기록은 `~/.config/mysc-expense/drafts/`에 저장합니다. `status`의 기본 상태는 마지막 로컬 기록이며, `--verify`의 `serverChecked`와 `error`로 현재 서버 확인 결과를 구분합니다.

- 완료 문서는 실제 서버에서 재확인하고 새로 생성하지 않습니다.
- PDF 업로드 완료, 연결키 발급 완료, ERP 저장 완료 등 확인된 단계에서 이어갑니다.
- `pdf_upload_attempted`, `link_attempted`, `erp_attempted`처럼 응답을 확인하지 못한 쓰기는 자동 재전송하지 않습니다.
- 전자결재 저장이 오류를 반환했어도 실제 연결된 문서를 찾으면 재조회하여 완료 여부를 판단합니다.
- 사용자가 상신하거나 문서 상태를 바꾼 경우에는 옛 초안을 자동 복원하지 않습니다. 삭제 상태가 조회된다고 해서 상신 완료라고 추정하지도 않습니다.
- 중복 방지는 로컬 기록과 현재 서버 검증을 함께 사용합니다. 다른 컴퓨터로 옮길 때에는 해당 계정의 기록을 안전하게 함께 옮기고, 기록을 삭제해 재시도하지 않습니다.

## 세금계산서·계산서 (양식 1210)

`taxinvoice.py`는 전자세금계산서·전자계산서 PDF로 양식 1210 지출결의를 임시보관합니다. 연결키 발급·ERP 저장·전자결재 임시보관·재조회와 중단·재개 규칙은 `expense.py`와 같습니다.

```sh
uv run taxinvoice.py read 세금계산서.pdf                      # 읽기만
uv run taxinvoice.py prepare --pdf 세금계산서.pdf [--pdf 2장째.pdf] \
  [--attach 카드이용내역.pdf] --out ~/.config/mysc-expense/state/tax-2026-09-a01.plan.json
uv run taxinvoice.py check  <plan>                            # 저장 전 재검증
uv run taxinvoice.py draft  <plan>                            # 임시보관
uv run taxinvoice.py status --verify
```

- **방식**: `[영수]`는 이미 결제한 건의 인식용(출금계좌 비움, 회사 계좌 수취, 결제일·승인번호 비고), `[청구]`는 지급요청(출금계좌 필수, 같은 거래처 계좌 수취)입니다. `--mode`로 바꿀 수 있습니다.
- **기본값**: 같은 거래처로 승인된 최근 1210 문서의 제목·적요·용도·프로젝트를 제안합니다. 처음 보는 거래처는 묻습니다. 수취 계좌는 직접 입력하지 않고 승인된 문서의 계좌 식별값만 재사용하며, 저장 후 복호화된 계좌번호를 다시 대조합니다.
- **검증**: 공급가액+세액=합계, 승인번호 날짜=작성일자, 공급받는자=회사, 같은 증빙일·합계·거래처의 기존 1210 문서(반려 제외) 차단, 회계일·증빙일 연도, 용도의 세액 처리, 첨부 PDF 해시를 확인합니다. 저장 후에는 ERP 행·증빙구분 이름·본문 비고·첨부 다운로드 해시까지 재조회합니다.
- **결제 짝**: 인식용이면 작성일부터 31일 안의 미반영 카드 거래 중 합계가 같은 것을 찾습니다. 카드 거래는 카드 결의에서 빼지 않습니다.
- **범위 밖**: 수정세금계산서·음수 금액, 표준 서식이 아닌 PDF·스캔본, 원천징수 대상 외부인건비, 예산통제 용도, 수취 계좌 이력이 없는 첫 거래.
- 작업 기록은 `~/.config/mysc-expense/tax-drafts/`에 승인번호 기준으로 저장해 같은 세금계산서를 두 번 저장하지 않습니다.
- `uv run test_taxinvoice.py`는 가상 세금계산서로 읽기·검토안·본문·저장 재개를 검증합니다. 본문 생성은 승인된 실제 문서(2026-05)의 바인딩 데이터로 재현해 저장된 본문과 텍스트가 일치함을 별도로 확인했습니다.

## 선급비용 상계 — 사업용 체크카드 (양식 1216)

`prepaid.py`는 사업비 통장 체크카드 사용분을 사업별·월별 1216 지출결의로 만듭니다. 사업·카드·제목·지급요청일 규칙·용도·적요·본문 하단(은행·계좌·비고)은 코드에 정해 두지 않고, 실행할 때마다 본인의 최근 12개월 승인 1216 문서를 조회해 정합니다. 통장 거래내역(xls·xlsx·csv·html)을 주면 그룹웨어 카드 거래와 금액·날짜로 대조하고, 승인 후 취소된 짝과 이체를 구분합니다.

```sh
uv run prepaid.py projects                       # 과거 문서로 본 사업·카드 목록
uv run prepaid.py prepare --month 2026-11 --statement 통장.xls --out ~/.config/mysc-expense/state/prepaid.plan.json
uv run expense.py inspect <plan>                 # 질문 확인, 이후 edit·exclude·check·draft는 법인카드와 같음
```

진행 절차는 [PREPAID.md](PREPAID.md)에 있습니다. `uv run test_prepaid.py`는 가상 사업·통장으로 제목·본문 하단·통장 대조·행 제안을 검증합니다.

## 그룹웨어 조회 API (`amaranth.py`)

열람 권한이 있는 전자결재 문서를 찾고 읽는 조회 전용 계층입니다. Claude 스킬과 GPT 함수 호출이 같은 카탈로그를 씁니다.

```sh
uv run amaranth.py browser    # 분리된 프로필의 연결용 Chrome 창 (로그인은 사용자가)
uv run amaranth.py login      # 그 창의 로그인 세션을 저장 (expense.py와 공유)
uv run amaranth.py ops        # 조회 작업 목록
uv run amaranth.py call document_search '{"doc_no": "MYSC-2025-9001"}'
uv run amaranth.py tools --format openai   # GPT 함수 정의
```

- 출력은 주민등록번호·계좌번호를 가립니다. 카탈로그 밖 경로(저장·읽음 처리 등)는 호출하지 않습니다.
- API 근거와 확장 방법은 [API_MAP.md](API_MAP.md), GPT 연결은 [GPT.md](GPT.md)를 보세요.

## 검증과 현재 범위

```sh
uv run test_amaranth.py
uv run test_expense.py
uv run test_expense.py /비공개/실제.plan.json /비공개/신규양식조회.json /비공개/저장기록.json
```

비공개 원본 PDF로 건수·총액 추출, 해외 거래 청구액 수정안, 모호한 연결 질문, 적요 규칙과 일회성 확인 분리를 검증했습니다. 비공개 저장 문서 데이터로 단계별 중단·재개와 저장 후 오류 응답을 재현하여 중복 쓰기 방지를 검증했습니다. 이 재현은 메모리 클라이언트이며 서버에 새로 저장하지 않습니다. 원본 PDF·개인 프로필·실제 거래·저장 기록은 저장소에 포함하지 않습니다.

사용자별로 다른 승인 패턴을 분리하고, 야근 택시비 검토·관련 이력 조회·미확인 저장 차단도 검사했습니다. 실제 다른 직원 계정이나 Astra/Opus의 판단 정확도를 검증한 것은 아닙니다.

실제 서버에서 정상 인증, `prepare` 조회, 문서 상태 변화 감지, 임시보관·영수증 연결·PDF 업로드와 다운로드를 검증했습니다. 재사용 기능 개발 중에는 운영 문서를 추가하거나 수정하지 않았습니다.

2026-09-08 실서버에서 PDF 없는 경로를 한 사이클 검증했습니다. `preview`로 8건 961,901원을 수집해 `dates`·`edit`·`check`를 거쳐 임시보관까지 성공했습니다. 이때 확인된 사항은 다음과 같습니다.

- `preview`는 PDF 없이 `check`까지 통과하지만 `statementCount`/`statementTotal`이 비어 있어 **누락 검증이 없습니다.** 외화·부분취소(`amount_mismatch`)도 PDF 대조에서만 잡히므로, 실제 상신용 초안은 `prepare` 경로를 사용하십시오.
- 용도(`cashCd`)를 입력하면 그 코드에 따라 `프로젝트 필수`가 새로 생길 수 있습니다. 필수 항목은 용도에 종속적입니다.
- 카드 승인 전표에는 결제 시각(`formatedIssDtTime`)만 있고 출발·도착 시각은 없습니다. `takeDt`/`returnDt`는 카드 결제에서 채워지지 않습니다. 야근 택시비의 출발 시각은 사용자에게 확인해야 합니다.
- 서버 응답을 그대로 보관하므로 검토안 JSON의 `source.receipts[].cardNb`에 카드번호 원본이 들어갑니다. 검토안·검토 화면 파일은 `0600`으로 생성되며 검토 화면 HTML에는 카드번호가 포함되지 않습니다.

지원 범위는 MYSC 그룹웨어의 양식 1211, 본인·현재 부서 카드 거래, 지정한 한 사용월의 현대카드 텍스트 인쇄 PDF입니다. 다른 카드사·스캔본·할부·달을 걸친 명세서는 자동 해석하지 않습니다. 그룹웨어 양식 또는 API가 바뀌면 검증에서 중단할 수 있습니다. 인증정보나 PDF 거래 내용은 소스에 고정되어 있지 않습니다.

## 고정된 연동 범위와 입력값

| 구분 | 처리 방식 |
| --- | --- |
| 사원·부서·회사·인증정보 | 정상 로그인 세션에서 읽음 |
| 카드·기본 프로젝트·영구 분류 규칙 | 사용자가 만드는 로컬 개인 프로필에서 읽음 |
| 사용월·금액·가맹점 | 실행 인수, 원본 카드 거래, PDF에서 읽음 |
| 용도·프로젝트·지급수단 코드 | 현재 그룹웨어 조회값 사용. 지급수단 미조회·중복 시 임의 코드로 대체하지 않고 중단 |
| 그룹웨어 주소·요청 경로 | MYSC의 현재 연동에 한정한 고정값 |
| 양식 1211·1210·전자결재 반복 표·상태 코드 | 검증한 연동 규격(1211 2행, 1210 3행 반복)에 한정. 다른 양식으로 범용 전환하는 설정은 제공하지 않음 |
| PDF 열 구조 | 현대카드 텍스트 인쇄 서식에 한정. 행 개수와 청구액은 고정하지 않음 |
| 제안 기준·기본 날짜 | 최근 183일의 본인 승인 이력, 최소 2개 문서의 일치, 사용월 말일·한국 날짜 기준 작성일 |

테스트의 기본 입력은 가상 사용자·가상 카드입니다. 선택적인 실제 파일 검증은 사용자가 로컬에서 전달한 비공개 파일을 읽으며, 해당 파일을 저장소에 복사하지 않습니다. 모든 회사·카드사·양식에 대응하는 범용 연동 도구는 아닙니다.

## 라이선스

[MIT](LICENSE)
