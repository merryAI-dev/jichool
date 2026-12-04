# /// script
# requires-python = ">=3.10"
# dependencies = ["pypdfium2>=4.30", "xlrd>=2", "openpyxl>=3.1"]
# ///
"""실행: uv run test_prepaid.py  (네트워크 없음, 가상 사업·가상 카드·가상 통장)"""
import csv
import io
import json
from pathlib import Path
import tempfile

import expense as ex
import prepaid as pp

# 1216 양식과 같은 모양: 기본정보 표, 지출 행 표(머리 2행 + 거래당 2행), 하단 '이름 | 기본 글자' 칸
TEMPLATE = ('<table><tr><td>작성자</td><td><input mapping_key="empName"></td><td>회계일자</td><td><input mapping_key="isuDt"></td></tr></table>'
            '<table mapping_key="table2"><tr><td>순번</td></tr><tr><td>프로젝트</td></tr>'
            '<tr><td><input mapping_key="detailSeq"></td><td><input mapping_key="rmkDc"></td></tr>'
            '<tr><td><input mapping_key="trNm"></td><td><input mapping_key="sumAm"></td></tr></table>'
            '<table><tr><td colspan="2"><p><b><span>사업용 계좌의 정보를 기재해주세요</span></b></p></td></tr>'
            '<tr><td align="center"><p><b><span>은행명</span></b></p></td><td><p style="a"><span style="b">국민</span></p></td></tr>'
            '<tr><td align="center"><p><b><span>계좌번호</span></b></p></td><td><p style="a"><span style="b">000-000-000</span></p></td></tr>'
            '<tr><td align="center"><p><b><span>비고</span></b></p></td><td><p style="a"><span style="b">경영기획팀 전달사항</span></p></td></tr>'
            '</table>')


def doc(link, isu, project, rows, title="선급비용 상계_가상사업 체크카드 사용분(10.01~10.31)", pay=None):
    return {"document": {"linkKey": link}, "head": {"isuDt": isu, "docTitle": title, "approState": "1", "linkKey": link},
            "detail": [dict(row, pjtCd=project[0], pjtNm=project[1], payDt=pay or isu) for row in rows]}


def check_title_and_dates():
    cases = [("선급비용 상계_가 체크카드 사용분(10.01~10.31)", "선급비용 상계_가 체크카드 사용분(11.01~11.30)"),
             ("선급비용 상계_가_체크카드 사용분(25.10.01~25.10.31)", "선급비용 상계_가_체크카드 사용분(26.11.01~26.11.30)"),
             ("선급비용 상계_가_체크카드 사용분(8.1~ 8.31)", "선급비용 상계_가_체크카드 사용분(11.1~ 11.30)"),
             ("선급비용 상계_가 체크카드 사용분(1.01~1.31)", "선급비용 상계_가 체크카드 사용분(11.01~11.30)"),
             ("선급비용 상계_가(나) 체크카드 사용분(2025.08.01~2025.08.31.)", "선급비용 상계_가(나) 체크카드 사용분(2026.11.01~2026.11.30.)")]
    for before, after in cases:
        assert pp.period_title(before, "20261101", "20261130") == after, (before, pp.period_title(before, "20261101", "20261130"))
    assert pp.period_title("선급비용 상계_가 체크카드 사용분", "20261101", "20261130") is None
    assert pp.month_range("2026-02") == ("20260201", "20260228") and pp.months_before("20261130", 12) == "20251101"
    same = [doc("a", "20261031", ("P1", "가"), [{}]), doc("b", "20260930", ("P1", "가"), [{}])]
    assert pp.pay_date_rule(same + [doc("c", "20260831", ("P1", "가"), [{}], pay="20260829")])["rule"] == "month-end"
    assert pp.pay_date_rule([doc("c", "20260831", ("P1", "가"), [{}], pay="20260829")])["rule"] == ""
    print("제목·날짜: 지난 제목의 기간 표기 모양 유지(0 채움·연도·띄어쓰기), 지급요청일 규칙은 과거 문서 과반 통과")


def check_body_fields():
    labels = pp.template_labels(TEMPLATE)
    assert [item["label"] for item in labels] == ["은행명", "계좌번호", "비고"], labels
    previous = TEMPLATE.replace(">국민<", ">신한<").replace(">000-000-000<", ">100-000-123456<").replace(
        ">경영기획팀 전달사항<", ">* 큰 금액은 증빙 첨부<br>두 번째 줄<")
    fields = pp.body_fields(labels, previous)
    assert fields == {"은행명": "신한", "계좌번호": "100-000-123456", "비고": "* 큰 금액은 증빙 첨부\n두 번째 줄"}, fields
    assert pp.body_fields(labels, "<p>옛 문서</p>")["비고"] == "경영기획팀 전달사항"   # 과거에 없으면 양식 기본값
    body = ex.fill_labeled_cells(TEMPLATE, fields)
    assert ">신한<" in body and ">100-000-123456<" in body and "증빙 첨부<br>두 번째 줄" in body and ">국민<" not in body
    assert '<p style="a"><span style="b">신한</span></p>' in body   # 글자 서식 유지
    try:
        ex.fill_labeled_cells(TEMPLATE.replace("비고", "메모"), {"비고": "x"})
        raise AssertionError("없는 칸은 멈춰야 함")
    except ex.ExpenseError:
        pass
    binding = {"ITEMS": {"empName": "가상 사용자", "isuDt": "2026.11.30"},
               "TABLE": {"table2": {"group": [{"items": {"detailSeq": "1", "rmkDc": "가상 적요", "trNm": "가게",
                                                          "sumAm": {"type": "hyperlink", "title": "1,000",
                                                                    "href": "/#/popup?callComp=APB1020PCard&coCd=1000&issDt=20261103&issSq=1"}}}]}}}
    initial = {"mainhtml": TEMPLATE, "html": "<h1>_DF10_</h1>_DF01__DF02__DF03__DF04_<div>_DF11_</div>",
               "resultMap": {"outProcessForm": {"outBindData": json.dumps(binding)}}}
    plan = {"head": {"docTitle": "t"}, "native": {"wrap": False, "fields": fields}}
    contents = ex.native_contents(initial, {"deptName": "", "empName": ""}, plan, "2026-12-03")
    assert "_DF" not in contents and "<h1>" not in contents and ">신한<" in contents and "가상 적요" in contents
    ex.verify_native_links(contents, [{"coCd": "1000", "cardDt": "20261103", "cardSq": 1}])
    wrapped = ex.native_contents(initial, {"deptName": "", "empName": ""}, dict(plan, native={"wrap": True, "fields": fields}), "2026-12-03")
    assert "<h1>t</h1>" in wrapped and "divInterJson" in wrapped
    print("본문 하단: 양식에서 칸 이름 찾기·과거 문서 값 읽기(여러 줄)·서식 유지·결재란 머리 유무 통과")


def card(day, merchant, amount, seq, regnb=""):
    return {"coCd": "1000", "issDt": day, "issSq": seq, "sunginNb": f"9{seq:05d}", "sunginAm": amount, "vatAm": 0,
            "chainName": merchant, "chainRegnb": regnb, "cardCd": "C1", "cardNm": "가상체크카드_1", "liqWs": "4"}


def plan_with(cards):
    rows = []
    for c in cards:
        rows.append({"identity": ex.identity(c), "expense": {"cardDt": c["issDt"], "trNm": c["chainName"], "sumAm": c["sunginAm"],
                                                             "cashCd": "", "rmkDc": "", "pjtCd": ""}})
    return {"rows": rows, "source": {"cards": cards}}


def check_bank_statement():
    folder = Path(tempfile.mkdtemp())
    path = folder / "통장.csv"
    path.write_text("거래내역조회\n계좌번호,100-000-123456\n조회기간,2026.11.01 ~ 2026.11.30\n\n"
                    "거래일자,시간,적요,출금(원),입금(원),내용,잔액(원)\n"
                    "2026-11-03,17:55:29,체크,\"17,670\",0,가게A,1\n"
                    "2026-11-05,10:00:00,체크,1084,0,Grab*,1\n"
                    "2026-11-05,10:00:04,체크,0,1084,Grab*,1\n"
                    "2026-11-06,09:00:00,체크,5000,0,가게B,1\n"
                    "2026-11-07,09:00:00,체크,7777,0,모르는가게,1\n"
                    "2026-11-20,09:00:00,카드결,98500,0,ONEPAYJ*HOTEL,1\n"
                    "2026-11-26,15:12:53,BZ뱅크,821122,0,인건비,1\n"
                    "2026-11-27,15:12:53,모바일,0,1662,반환,1\n", encoding="cp949")
    statement = pp.read_bank_statement(path)
    assert statement["account"] == "100000123456" and len(statement["rows"]) == 8 and statement["rows"][0]["out"] == 17670
    cards = [card("20261103", "가게A", 17670, 1), card("20261104", "가게B", 5000, 2), card("20261110", "가게C", 3000, 3),
             card("20261117", "ONEPAYJ*HOTEL ABC", 100000, 4)]
    plan = plan_with(cards)
    result = pp.reconcile_bank(plan, statement)
    assert result["cardMatched"] == {"count": 3, "total": 121170}, result["cardMatched"]
    assert result["rowMatches"] == {"1": "20261103", "2": "20261106", "4": "20261120"}  # 2행은 이틀 늦게, 4행은 해외 정산
    assert [(f["row"], f["diff"]) for f in result["fxMatched"]] == [(4, -1500)]  # 환율 정산 차이
    assert [c["amount"] for c in result["cancelled"]] == [1084]                  # 승인 후 취소 짝은 질문하지 않음
    assert result["unmatchedCardRows"] == [3]                                     # 통장에 없는 카드 거래
    assert [r["out"] for r in result["unmatchedBankCard"]] == [7777]              # 카드처럼 보이는 출금(같은 '적요')
    assert result["otherOut"] == {"count": 1, "total": 821122, "labels": {"BZ뱅크": 1}}
    assert result["inflow"] == {"count": 1, "total": 1662} and len(result["questions"]) == 1
    # 거래내역서가 기준: 출금일·출금액으로 바꾸고, 이 달 출금이 없는 카드 거래는 뺀다.
    for item in plan["rows"]:
        item["expense"].update(issDt=item["expense"]["cardDt"], vatAm=0, supAm=item["expense"]["sumAm"], payDt="20261130", empCd="E1")
    plan["source"].update(cashTypes=[], dateRules={"syscfg": []}, accountingDate="20261130")
    changed, excluded = pp.apply_bank_basis(plan, result, path)
    assert [(c["row"], c["to"]) for c in changed] == [(2, {"date": "20261106", "amount": 5000}), (4, {"date": "20261120", "amount": 98500})]
    assert [e["row"] for e in excluded] == [3] and plan["rows"][2]["excluded"]
    adj = plan["rows"][3]["amountAdjustment"]
    assert adj["source"] == "bankStatement" and adj["amount"] == 98500 and adj["originalRemaining"] == 100000
    assert plan["rows"][3]["expense"]["supAm"] == 98500 and plan["rows"][1]["expense"]["sumAm"] == 5000
    html_file = folder / "통장.xls"
    html_file.write_text("<html><meta charset='utf-8'><table><tr><td>계좌번호</td><td>100-000-123456</td></tr>"
                         "<tr><td>거래일</td><td>찾으신금액</td><td>맡기신금액</td><td>내용</td></tr>"
                         "<tr><td>2026.11.03</td><td>17,670</td><td>0</td><td>가게A</td></tr></table></html>", encoding="utf-8")
    parsed = pp.read_bank_statement(html_file)
    assert parsed["rows"][0] == {"date": "20261103", "time": "", "out": 17670, "in": 0, "texts": ["가게A"]}, parsed["rows"]
    print("통장: 머리글로 열 찾기(csv·html), 계좌번호, 금액·날짜 대조(당일→3일)·해외 정산 차이, 취소 짝, 거래내역서 기준 적용·미출금 제외, 빠진 카드·카드 같은 출금·이체 구분 통과")


def check_proposals():
    project, other = ("P1", "가상사업"), ("P2", "다른사업")
    history = [
        doc("L1", "20260930", project, [{"trNm": "Grab* A-OLD1", "regNb": "", "cashCd": "0708", "rmkDc": "가_9월 출장 택시비", "cardCd": "C1"},
                                        {"trNm": "구독서비스", "regNb": "123", "cashCd": "0704", "rmkDc": "가_구독 정기 결제(9월)", "cardCd": "C1"}]),
        doc("L2", "20261031", project, [{"trNm": "Grab* A-OLD2", "regNb": "", "cashCd": "0708", "rmkDc": "가_10월 출장 택시비(공항)", "cardCd": "C2"},
                                        {"trNm": "구독서비스", "regNb": "123", "cashCd": "0704", "rmkDc": "가_구독 정기 결제(10월)", "cardCd": "C2"}]),
        doc("L3", "20261031", other, [{"trNm": "항공사", "regNb": "999", "cashCd": "0708", "rmkDc": "나_항공권", "cardCd": "C9"}],
            title="선급비용 상계_다른사업 체크카드 사용분(10.01~10.31)")]
    groups = pp.group_projects(history)
    assert set(groups) == {"P1", "P2"} and groups["P1"]["cardCodes"] == {"C1", "C2"} and len(groups["P1"]["documents"]) == 2
    cards = [card("20261103", "Grab* A-NEW1", 12000, 1), card("20261104", "구독서비스", 9900, 2, "123"),
             card("20261105", "항공사", 300000, 3, "999"), card("20261106", "처음가게", 5000, 4)]
    plan = plan_with(cards)
    for item in plan["rows"]:
        item["expense"].update(cashNm="")
    cash = [{"typeCd": "0704", "typeNm": "기타지급수수료"}, {"typeCd": "0708", "typeNm": "여비교통비"}]
    pp.propose_rows(plan, groups["P1"], cash, [{"pjtCd": "P1", "pjtNm": "가상사업"}], 11, groups["P2"]["documents"])
    grab, subscription, airline, new = (item["expense"] for item in plan["rows"])
    assert grab["cashCd"] == "0708" and grab["rmkDc"] == "가_11월 출장 택시비(공항)" and grab["pjtCd"] == "P1"   # 최근 적요, 월 바꿈
    assert plan["rows"][0]["matchBasis"] == "가맹점 이름 앞부분 일치" and len(plan["rows"][0]["historyOptions"]["rmkDc"]) == 2
    assert subscription["rmkDc"] == "가_구독 정기 결제(11월)" and plan["rows"][1]["matchBasis"] == "같은 가맹점"
    assert airline["cashCd"] == "0708" and airline["rmkDc"] == "" and airline["pjtCd"] == "P1"   # 다른 사업에선 용도만
    assert plan["rows"][2]["matchBasis"].startswith("다른 사업 문서")
    assert new["cashCd"] == "" and new["rmkDc"] == "" and new["pjtCd"] == "P1" and plan["rows"][3]["matchBasis"] == "과거 이력 없음"
    assert pp.stem("THE UPPER ROOM SG") == "theupper" and pp.stem("Grab* A-1") == "grab" and pp.stem("CU") == ""
    assert pp.shift_month_words("가_10월 출장(10월분)", 10, 11) == "가_11월 출장(11월분)"
    assert pp.shift_month_words("가_110월", 10, 11) == "가_110월"
    groups_out = pp.ask_groups({"rows": [{"expense": dict(r["expense"], cashNm="")} for r in plan["rows"]]},
                               [{"row": 1, "field": "rmkDc", "message": "m"}, {"row": 4, "message": "용도 확인 필요"}])
    assert [g["rows"] for g in groups_out] == [[1], [4]]
    print("행 제안: 사업 안 같은 가맹점→이름 앞부분→다른 사업(용도만), 최근 적요·월 바꿈, 프로젝트 기본값, 질문 묶기 통과")


def check_cards_multi():
    class Fake(ex.Client):
        def __init__(self):
            self.erp = {"companyCode": "1000"}
        def card_list(self, start, end):
            return [{"cardCd": "C1", "cardNm": "가_1", "cardFg": "1"}, {"cardCd": "C2", "cardNm": "가_2", "cardFg": "1"},
                    {"cardCd": "C3", "cardNm": "나_1", "cardFg": "1"}]
        def post(self, path, params):
            if path.endswith("0ap00029"):
                assert [row["baNb"] for row in params["baNbList"]] == ["C1", "C2"]
                return [{"issDt": "20261103", "issSq": 1, "coCd": "1000"}, {"issDt": "20261104", "issSq": 2, "coCd": "1000"}]
            return [{"cardCd": "C1", "issDt": "20261103", "issSq": 1, "appYn": "N", "sunginAm": 100, "appSumAm": 0},
                    {"cardCd": "C2", "issDt": "20261104", "issSq": 2, "appYn": "N", "sunginAm": 200, "appSumAm": 0}]
    rows = Fake().cards("20261101", "20261130", ["가_1", "가_2"])
    assert [row["cardNm"] for row in rows] == ["가_1", "가_2"]
    for bad in (["가_1", "가_1"], ["없음"], []):
        try:
            Fake().cards("20261101", "20261130", bad)
            raise AssertionError(bad)
        except ex.ExpenseError:
            pass
    assert ex.card_label(["가_1", "가_2"]) == "가_1, 가_2" and ex.card_label("가_1") == "가_1"
    print("카드: 한 사업의 여러 카드를 한 번에 조회, 중복·없는 카드 차단 통과")


def check_sheet_memos():
    folder = Path(tempfile.mkdtemp())
    path = folder / "시트.csv"
    rows = [["안내", "통장 실거래일 기준으로 잡아 cashflow로 연동되게 해두었으니 참고 부탁드립니다. 통장에 찍힌 입출금 금액을 기준으로 수식을 걸어둠"],
            ["", "<출금합계>"],
            ["작성자", "[기준]\n통장 실제 입출금 거래일", "통장에 찍힌\n입/출금액", "사업비 사용액", "상세 적요(지출결의 적요와 동일)"],
            ["가", "2026-11-12", "10,890", "9,900", "가_홈페이지 유지비"],
            ["가", "2026-11-12", "", "990", "부가세"],
            ["가", "2026-11-24", "1,610,048", "", "가_숙소비 A"],
            ["가", "2026-11-24", "383,155", "", "가_숙소비 B"],
            ["가", "2026-11-25", "5,000", "", "가_다른 거래"]]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        csv.writer(handle).writerows(rows)
    sheet = pp.read_budget_sheet(path)
    assert [r["amount"] for r in sheet["rows"]] == [10890, 1610048, 383155, 5000]   # 통장 금액 열(사용액 열 아님)
    assert pp.read_budget_sheet(path, "E")["rows"][0]["memo"] == "가_홈페이지 유지비"
    plan = plan_with([card("20261112", "나이스", 10890, 1), card("20261121", "호텔", 1993203, 2), card("20261126", "식당", 7000, 3)])
    plan["rows"][1]["expense"]["cardDt"] = "20261121"
    for item, day in zip(plan["rows"], ("20261112", "20261124", "20261126")):
        item["expense"].update(issDt=day, vatAm=0, supAm=item["expense"]["sumAm"], payDt="20261130", empCd="E1", cashCd="0708")
        item["proposed"] = {}
    plan["source"].update(cashTypes=[{"typeCd": "0708", "typeNm": "여비교통비"}], dateRules={"syscfg": []}, accountingDate="20261130")
    result = pp.apply_sheet_memos(plan, sheet)
    assert [(a["row"], a["memo"]) for a in result["applied"]] == [(1, "가_홈페이지 유지비")]
    assert plan["rows"][0]["expense"]["rmkDc"] == "가_홈페이지 유지비" and "rmkDc" in plan["rows"][0]["confirmedFields"]
    assert [(s["row"], [x["line"] for x in s["parts"]]) for s in result["splits"]] == [(2, [6, 7])]   # 나눠 적은 줄은 묻는다
    assert plan["rows"][1]["expense"]["rmkDc"] == "" and [m["row"] for m in result["missing"]] == [3]
    print("시트: 안내 문단 건너뛰고 머리글 찾기·통장 금액 열·열 글자 지정, 날짜·금액 1:1 적요 그대로, 나눠 적은 줄·없는 줄 질문 통과")


def check_attachments_and_trips():
    folder = Path(tempfile.mkdtemp())
    xls = folder / "예금거래내역서.xls"
    xls.write_bytes(b"fake xls bytes")
    entry = ex.file_entry(xls)
    assert entry["bytes"] == len(xls.read_bytes()) and len(entry["sha256"]) == 64
    for bad in ("메모.txt", "가짜.pdf"):
        (folder / bad).write_bytes(b"not a pdf")
        try:
            ex.file_entry(folder / bad)
            raise AssertionError(bad)
        except ex.ExpenseError:
            pass
    sent = []
    class Capture:
        def open(self, request, timeout):
            sent.append(request)
            return io.BytesIO(b'{"resultCode":0,"resultData":{"list":[{"fileId":"F1"}]}}')
    client = ex.Client({"token": "T", "signKey": "K", "erp": {"companyCode": "1000"}, "uc": {}})
    client.opener = Capture()
    assert client.post("/ecm/ecm001A01", {"moduleGbn": "EAP"}, pdf=xls)["list"][0]["fileId"] == "F1"
    assert b"Content-Type: application/vnd.ms-excel" in sent[0].data and "예금거래내역서.xls".encode() in sent[0].data

    plan = plan_with([card("20261102", "항공", 1000, 1), card("20261106", "비자", 200, 2), card("20261110", "카페", 50, 3)])
    memos = ["가_11월 베트남 출장 항공권 (가, 나)", "가_11월 인도네시아 출장 비자 (나)", "가_사무실 다과"]
    for item, memo in zip(plan["rows"], memos):
        item["expense"]["rmkDc"] = memo
    trips = pp.trip_mentions(plan)
    assert [(t["place"], t["rows"]) for t in trips] == [("베트남", [1]), ("인도네시아", [2])]
    class Search:
        def post(self, path, params):
            assert path == "/eap/eap110A46" and params["sTitle"] == "출장"
            rows = [{"DOC_ID": 1, "FORM_ID": 1199, "DOC_TITLE": "[다른사업] 인도네시아 11월 출장 신청서", "REP_DT": "2026-10-20"},
                    {"DOC_ID": 2, "FORM_ID": 1199, "DOC_TITLE": "해외 출장 계획서(11.15 - 11.21 인도네시아)", "REP_DT": "2026-10-27"},
                    {"DOC_ID": 3, "FORM_ID": 1199, "DOC_TITLE": "해외 출장 계획서(10.18 - 10.23 인도네시아)", "REP_DT": "2026-10-06"},
                    {"DOC_ID": 4, "FORM_ID": 1210, "DOC_TITLE": "11월 인도네시아 출장 숙박비", "REP_DT": "2026-11-02"},
                    {"DOC_ID": 5, "FORM_ID": 1199, "DOC_TITLE": "해외 출장 계획서(11.24 - 11.27 베트남)", "REP_DT": "2026-11-13"}]
            return {"list": rows}
    found = pp.trip_candidates(Search(), trips, "2026-11")
    assert [c["docId"] for c in found[0]["candidates"]] == [5]
    assert [c["docId"] for c in found[1]["candidates"]] == [2, 3, 1]              # 같은 달 → 다른 달 → 다른 사업 표시
    print("첨부: 엑셀·한글 등 형식 확인·가짜 PDF 차단·업로드 형식, 출장: 적요에서 장소 찾기·출장계획서(1199) 후보 순서 통과")


def check_company_rules():
    memos = ["가_11월 베트남 출장 항공권 (가나다, 라마바)",            # 1 직원만 → 여비교통비
             "가_11월 베트남 출장 항공권 (외부기관 홍길동)",           # 2 외부인 → 사업활동비
             "가_11월 베트남 출장 렌트카 편도 (외부A 김일, 외부B 이이)",  # 3 → 사업활동비
             "가_11월 베트남 출장_대관비 (재결제)",                    # 4 대관비 → 사업활동비
             "가_11월 인도네시아 출장 렌트카",                         # 5 누구인지 모름 → 질문
             "가_11월 베트남 출장 항공권 (가나다, 외부기관 홍길동)",   # 6 외부인 1명이라도 → 사업활동비
             "가_11월 베트남 출장_숙소비 (재결제)_가나다 외 전체 (3급, 단가 50% 추가 적용)",  # 7 → 질문
             "가_11월 인도네시아 출장 오찬 회의비 식대 (외부 1인, MYSC 2인)",   # 8 외부인 회의 식대 → 회의비
             "가_11월 베트남 출장 여행자보험 (MYSC 3인)",              # 9 직원만 → 여비교통비
             "가_외부 미팅 음료 (외부사 1인, MYSC 1인)",               # 10 → 회의비
             "가_홍보 홈페이지 유지비"]                                # 11 기타지급수수료 → 건드리지 않음
    plan = plan_with([card("20261102", f"가맹{i}", 1000 + i, i) for i in range(1, len(memos) + 1)])
    start = ["0708", "0708", "0708", "0708", "0708", "0708", "0708", "0707", "0708", "0707", "0704"]
    for item, memo, code in zip(plan["rows"], memos, start):
        item["expense"].update(rmkDc=memo, cashCd=code, issDt="20261102", payDt="20261130", empCd="E1",
                               vatAm=0, supAm=item["expense"]["sumAm"])
    plan["source"].update(cashTypes=[{"typeCd": "0704", "typeNm": "기타지급수수료"}, {"typeCd": "0707", "typeNm": "사업활동비"},
                                     {"typeCd": "0708", "typeNm": "여비교통비"}, {"typeCd": "0711", "typeNm": "회의비"}],
                          dateRules={"syscfg": []}, accountingDate="20261130")
    changed, questions = pp.apply_company_rules(plan)
    assert [q.split("행")[0] for q in questions] == ["5", "7"], questions
    assert [i["expense"]["cashCd"] for i in plan["rows"]] == [
        "0708", "0707", "0707", "0707", "0708", "0707", "0708", "0711", "0708", "0711", "0704"], [i["expense"]["cashCd"] for i in plan["rows"]]
    assert all(q in plan["unresolved"] for q in questions)
    print("회사 기준: 외부인 1명이라도 → 사업활동비(회의 식대·음료는 회의비), 대관비 → 사업활동비, 직원만 → 여비교통비, 대상 모르면 질문 통과")

def check_budget_dept():
    old = {"head": {"docTitle": "a"}, "detail": [{"deptCd": "0013", "deptNm": "x"}]}
    new = {"head": {"docTitle": "b"}, "detail": [{"deptCd": "0092", "deptNm": "CIC 2"}] * 3 + [{"deptCd": "0013", "deptNm": "x"}]}
    group = {"pjtCd": "PP1", "pjtNm": "P", "documents": [old, new]}
    plan = {"head": {"pjtCd": ""}, "rows": [{"expense": {"deptCd": "0013"}, "proposed": {}} for _ in range(2)]}
    dept = pp.apply_budget_dept(plan, group)
    assert dept["deptCd"] == "0092" and plan["head"]["pjtCd"] == "PP1"
    assert all(item["expense"]["deptCd"] == "0092" and item["expense"]["deptNm"] == "CIC 2" for item in plan["rows"])
    assert pp.budget_dept({"documents": [{"head": {}, "detail": []}]}) is None


def check_two_row_header_and_near_date():
    import openpyxl
    folder = Path(tempfile.mkdtemp())
    path = folder / "시트.xlsx"
    book = openpyxl.Workbook()
    book.active.title = "cashflow(사용내역 연동)"
    sheet = book.create_sheet("사용내역(통장내역기준)")
    for row in [["법인카드 사용 시 실제 입출금 거래일은 통장 기준", None, None, None],
                [None, None, "통장에 찍힌 입/출금액", None],
                ["No.", "[기준] 통장 실제 입출금 거래일", None, "상세 적요(지출결의 적요와 동일하게)"],
                [1, "2026-11-03 00:00:00", 10200, "가_여행자보험_홍길동"],
                [2, "2026-11-16", 4889, "가_택시비(MYSC2인)"]]:
        sheet.append(row)
    book.save(path)
    read = pp.read_budget_sheet(path, "", "사용내역(통장")
    assert [(r["date"], r["amount"], r["memo"]) for r in read["rows"]] == [
        ("20261103", 10200, "가_여행자보험_홍길동"), ("20261116", 4889, "가_택시비(MYSC2인)")], read["rows"]
    plan = {"rows": [{"expense": {"issDt": "20261105", "sumAm": 10200, "rmkDc": "", "trNm": "KCP"}, "proposed": {}},
                     {"expense": {"issDt": "20261116", "sumAm": 4889, "rmkDc": "", "trNm": "Grab"}, "proposed": {}}],
            "source": {"cashTypes": [], "dateRules": {"syscfg": []}, "accountingDate": "20261130"}}
    original = ex.row_issues
    ex.row_issues = lambda row, source: []
    try:
        result = pp.apply_sheet_memos(plan, read)
    finally:
        ex.row_issues = original
    assert [a["row"] for a in result["applied"]] == [2, 1] and "통장 20261105" in result["applied"][1]["note"], result
    assert plan["rows"][0]["expense"]["issDt"] == "20261105"          # 날짜는 통장 그대로
    assert pp.person_kind("MYSC2인") == "internal" and pp.person_kind("MYSC 3인") == "internal"
    print("시트: 두 줄 머리글·엑셀 탭 지정, 7일 안 같은 금액 한 줄 적요(날짜는 통장), 'MYSC2인' 직원 인식 통과")


if __name__ == "__main__":
    check_title_and_dates()
    check_body_fields()
    check_bank_statement()
    check_proposals()
    check_cards_multi()
    check_sheet_memos()
    check_attachments_and_trips()
    check_company_rules()
    check_budget_dept()
    check_two_row_header_and_near_date()
