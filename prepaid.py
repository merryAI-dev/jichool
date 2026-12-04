#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["pypdfium2>=4.30", "xlrd>=2", "openpyxl>=3.1"]
# ///
"""선급비용 상계(사업용 체크카드, 양식 1216) 지출결의 검토안 CLI.

정해 둔 값이 없다. 사업 이름·카드·프로젝트·제목 형식·날짜 규칙·용도·적요·본문 하단(은행·계좌·비고)은
실행할 때마다 본인의 과거 승인 1216 문서를 조회해서 정한다. 과거 기록으로 하나로 정해지지 않는 것만 질문으로 남긴다.

검토안은 expense.py와 같은 모양이라 inspect·edit·exclude·review·check·draft·status는 expense.py 명령을 그대로 쓴다.
"""

import argparse
import calendar
import collections
import csv
import datetime as dt
import hashlib
import html
import io
import itertools
import json
from pathlib import Path
import re
import sys
import urllib.parse

import expense as ex
from expense import API, ExpenseError, identity, won
from statement import merchant_key

FORM_ID = 1216
KST = dt.timezone(dt.timedelta(hours=9))


# ---------------------------------------------------------------- 과거 기록

def month_range(month):
    year, number = map(int, month.split("-"))
    if not 1 <= number <= 12:
        raise ExpenseError("사용월은 YYYY-MM으로 지정하세요.")
    return f"{year:04d}{number:02d}01", f"{year:04d}{number:02d}{calendar.monthrange(year, number)[1]:02d}"


def months_before(day, months):
    date = dt.datetime.strptime(day, "%Y%m%d").date().replace(day=1)
    for _ in range(months):
        date = (date - dt.timedelta(days=1)).replace(day=1)
    return date.strftime("%Y%m%d")


def all_documents(client, start, end):
    """승인 여부와 상관없이 본인이 기안한 1216 문서 목록(같은 달 중복 확인용)."""
    rows = client.post(API + "0ap00001", {"appDateFrom": start, "appDateTo": end, "docTitle": "", "fromAm": "",
                                          "toAm": "", "docNo": "", "docStatus": "", "dateFg": "1"})
    return [row for row in rows or [] if str(row.get("formId")) == str(FORM_ID)]


def project_of(document):
    """문서의 사업 = 행에 가장 많이 쓴 프로젝트 코드."""
    counts = collections.Counter((row.get("pjtCd") or "", row.get("pjtNm") or "") for row in document["detail"]
                                 if row.get("pjtCd"))
    return counts.most_common(1)[0][0] if counts else ("", "")


def group_projects(history):
    groups = {}
    for document in sorted(history, key=lambda d: (d["head"].get("isuDt") or "", d["document"].get("linkKey") or "")):
        code, name = project_of(document)
        if not code:
            continue
        group = groups.setdefault(code, {"pjtCd": code, "pjtNm": name, "documents": [], "cardCodes": set()})
        group["documents"].append(document)
        group["pjtNm"] = name or group["pjtNm"]
        group["cardCodes"].update(row["cardCd"] for row in document["detail"] if row.get("cardCd"))
    return groups


def document_contents(client, link_key):
    linked = client.post(API + "0ap00020", {"linkKey": link_key})
    ids = {str(row["docId"]) for row in linked if row.get("docId")}
    if len(ids) != 1:
        raise ExpenseError("과거 문서의 전자결재 연결을 한 건으로 확인할 수 없습니다.")
    data = client.post("/eap/eap111A23", {"docId": int(ids.pop()), "docAuth": 0, "approkey": ""})
    contents = (data or {}).get("doc_contents") or ""
    if "%3C" in contents[:40].upper():
        contents = urllib.parse.unquote(contents)
    return {"docId": (data or {}).get("doc_id"), "docNo": (data or {}).get("doc_no"), "contents": contents}


def cell_text(cell):
    """칸 글자. 문단·줄바꿈은 줄로 남기고 나머지 태그는 지운다."""
    text = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>|</p>", "\n", cell, flags=re.I)))
    return "\n".join(re.sub(r"[ \t ​]+", " ", line).strip() for line in text.split("\n")
                     if re.sub(r"[\s​]", "", line))


def html_rows(contents):
    rows = []
    for row in re.findall(r"<tr\b.*?</tr>", contents or "", re.S | re.I):
        cells = [cell_text(cell) for cell in re.findall(r"<t[dh]\b.*?</t[dh]>", row, re.S | re.I)]
        if any(cells):
            rows.append(cells)
    return rows


def template_labels(mainhtml):
    """양식 본문 아래쪽 '이름 | 기본 글자' 2칸 행(예: 은행명·계좌번호·비고). 지출 행 표(table2)는 뺀다."""
    body = re.sub(r'<table\b[^>]*mapping_key="table2".*?</table>', "", mainhtml or "", flags=re.S | re.I)
    labels = []
    for row in re.findall(r"<tr\b.*?</tr>", body, re.S | re.I):
        if "mapping_key=" in row:
            continue
        cells = html_rows(row)
        if cells and len(cells[0]) == 2 and all(cells[0]):
            labels.append({"label": cells[0][0], "default": cells[0][1]})
    return labels


def body_fields(labels, contents):
    """과거 문서 본문에서 양식 하단 칸의 값을 읽는다. 과거 문서에 없는 칸은 양식 기본 글자를 그대로 둔다."""
    found = {row[0]: row[1] for row in html_rows(contents) if len(row) == 2 and row[0]}
    return {item["label"]: found.get(item["label"], item["default"]) for item in labels}


def digits(value):
    return re.sub(r"\D", "", str(value or ""))


# ---------------------------------------------------------------- 제목·날짜

DATE_TOKEN = re.compile(r"(\d{2,4}\.)?(\d{1,2})\.(\s*)(\d{1,2})(\.?)")


def period_title(previous, start, end):
    """지난 문서 제목의 사용기간 표기(괄호 안)를 같은 모양으로 새 달에 맞춘다.
    예: (10.01~10.31) → (11.01~11.30), (25.10.01~25.10.31) → (25.11.01~25.11.30), (8.1~ 8.31) → (9.1~ 9.30)"""
    groups = list(re.finditer(r"\(([^()]*~[^()]*)\)", previous))
    if not groups:
        return None
    group = groups[-1]
    tokens = list(DATE_TOKEN.finditer(group[1]))
    if len(tokens) != 2:
        return None
    values = []
    for token, day in zip(tokens, (start, end)):
        year, month, space, date, tail = token.groups()
        text = ""
        if year:
            text += (day[:4] if len(year) == 5 else day[2:4]) + "."
        text += day[4:6] if len(month) == 2 else str(int(day[4:6]))
        text += "." + space + (day[6:] if len(date) == 2 else str(int(day[6:]))) + tail
        values.append((token.start(), token.end(), text))
    inner = group[1]
    for begin, finish, text in reversed(values):
        inner = inner[:begin] + text + inner[finish:]
    return previous[:group.start(1)] + inner + previous[group.end(1):]


def pay_date_rule(documents):
    """지급요청일 = 회계처리일(말일)인 문서가 과반이면 말일, 아니면 정하지 않는다."""
    same = sum(all(row.get("payDt") == document["head"].get("isuDt") for row in document["detail"]) for document in documents)
    return {"rule": "month-end" if same * 2 > len(documents) else "", "sameAsAccounting": same, "documents": len(documents)}


# ---------------------------------------------------------------- 은행 거래내역

HEADER_DATE = re.compile(r"(거래)?일자|거래일|날짜")
HEADER_OUT = re.compile(r"출금|찾으신|지급")
HEADER_IN = re.compile(r"입금|맡기신")


def table_from_file(path, tab=""):
    """첫 탭을 읽는다. tab을 주면 엑셀 파일에서 그 이름(일부)의 탭을 읽는다."""
    raw = Path(path).read_bytes()
    suffix = Path(path).suffix.lower()
    if raw.lstrip()[:1] == b"<" or raw[:20].lower().find(b"<html") >= 0:
        text = raw.decode("utf-8", errors="ignore") if b"utf-8" in raw[:2000].lower() else raw.decode("cp949", errors="ignore")
        return html_rows(text)
    if suffix == ".xls" or raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        import xlrd
        sheet = xlrd.open_workbook(file_contents=raw).sheet_by_index(0)
        return [[str(sheet.cell_value(r, c)).strip() for c in range(sheet.ncols)] for r in range(sheet.nrows)]
    if suffix == ".xlsx" or raw[:2] == b"PK":
        import openpyxl
        book = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        sheet = book.worksheets[0]
        if tab:
            found = [ws for ws in book.worksheets if ws.title == tab] or [ws for ws in book.worksheets if tab in ws.title]
            if len(found) != 1:
                raise ExpenseError(f"'{tab}' 탭을 하나로 찾지 못했습니다. 탭: {', '.join(ws.title for ws in book.worksheets)}")
            sheet = found[0]
        return [["" if value is None else str(value).strip() for value in row] for row in sheet.iter_rows(values_only=True)]
    for encoding in ("utf-8-sig", "cp949"):
        try:
            return [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(raw.decode(encoding)))]
        except UnicodeDecodeError:
            continue
    raise ExpenseError("통장 거래내역 파일을 읽을 수 없습니다(xls·xlsx·csv·html).")


def number(value):
    text = str(value or "").replace(",", "").strip()
    if not text or text in ("-",):
        return 0
    try:
        return won(float(text))
    except (ValueError, ExpenseError):
        raise ExpenseError(f"통장 거래내역 금액을 읽을 수 없습니다: {value}") from None


def parse_day(value):
    text = str(value or "").strip()
    match = re.match(r"(\d{4})[.\-/년 ]\s*(\d{1,2})[.\-/월 ]\s*(\d{1,2})", text)
    if match:
        return f"{int(match[1]):04d}{int(match[2]):02d}{int(match[3]):02d}"
    if re.fullmatch(r"\d{8}", text):
        return text
    return ""


def read_bank_statement(path):
    """은행마다 다른 열 배치를 머리글 이름으로 찾는다. 계좌번호는 머리글 위쪽에서 찾는다."""
    table = table_from_file(path)
    header_index = next((i for i, row in enumerate(table)
                         if any(HEADER_DATE.search(c) for c in row) and any(HEADER_OUT.search(c) for c in row)), None)
    if header_index is None:
        raise ExpenseError("통장 거래내역에서 거래일자·출금 머리글을 찾을 수 없습니다.")
    header = table[header_index]
    column = lambda pattern: next((i for i, cell in enumerate(header) if pattern.search(cell)), None)
    date_col, out_col, in_col = column(HEADER_DATE), column(HEADER_OUT), column(HEADER_IN)
    time_col = column(re.compile(r"시간|시각"))
    text_cols = [i for i, cell in enumerate(header) if re.search(r"적요|내용|기재|메모|거래처|받는|보낸", cell)]
    account = ""
    for row in table[:header_index]:
        for i, cell in enumerate(row):
            if "계좌" in cell:
                account = next((digits(c) for c in row[i:] if len(digits(c)) >= 8), account)
    rows = []
    for row in table[header_index + 1:]:
        if date_col is None or date_col >= len(row):
            continue
        day = parse_day(row[date_col])
        if not day:
            continue
        rows.append({"date": day, "time": row[time_col] if time_col is not None and time_col < len(row) else "",
                     "out": number(row[out_col]) if out_col is not None and out_col < len(row) else 0,
                     "in": number(row[in_col]) if in_col is not None and in_col < len(row) else 0,
                     "texts": [row[i] for i in text_cols if i < len(row) and row[i]]})
    if not rows:
        raise ExpenseError("통장 거래내역에 거래 행이 없습니다.")
    return {"file": str(Path(path).resolve()), "account": account, "rows": rows,
            "period": {"from": min(r["date"] for r in rows), "to": max(r["date"] for r in rows)}}


def reconcile_bank(plan, statement, slack_days=3):
    """그룹웨어 카드 거래 ↔ 통장 출금을 금액·날짜로 맞춘다. 카드 행을 '체크' 같은 글자로 고르지 않는다.
    같은 날·같은 금액을 먼저, 그다음 slack_days 안의 같은 금액을 짝짓는다."""
    out_rows = [dict(row, index=i) for i, row in enumerate(statement["rows"]) if row["out"] > 0]
    used, matches = set(), {}
    items = [(n, item) for n, item in enumerate(plan["rows"], 1) if not item.get("excluded")]
    for exact in (True, False):
        for n, item in items:
            if n in matches:
                continue
            row = item["expense"]
            day = dt.datetime.strptime(row["cardDt"], "%Y%m%d").date()
            for bank in out_rows:
                if bank["index"] in used or bank["out"] != row["sumAm"]:
                    continue
                gap = (dt.datetime.strptime(bank["date"], "%Y%m%d").date() - day).days
                if (exact and gap == 0) or (not exact and 0 <= gap <= slack_days):
                    matches[n] = bank["index"]
                    used.add(bank["index"])
                    break
    # 해외 결제: 통장 출금액이 환율 정산으로 승인액과 조금 다르다. 통장 내용에 가맹점 이름 앞부분이 있고
    # fx_days 안·fx_rate 안의 금액이면 차이가 가장 작은 짝부터 맞춘다. 금액 차이는 그대로 보여 준다.
    fx_days, fx_rate, fx = 10, 0.03, {}
    pairs = []
    for n, item in items:
        if n in matches:
            continue
        row = item["expense"]
        key = stem(row.get("trNm"))
        if not key:
            continue
        day = dt.datetime.strptime(row["cardDt"], "%Y%m%d").date()
        for bank in out_rows:
            if bank["index"] in used or not any(merchant_key(t).startswith(key) for t in bank["texts"][1:]):
                continue
            gap = (dt.datetime.strptime(bank["date"], "%Y%m%d").date() - day).days
            diff = abs(bank["out"] - row["sumAm"]) / max(row["sumAm"], 1)
            if 0 <= gap <= fx_days and diff <= fx_rate:
                pairs.append((diff, gap, n, bank["index"]))
    for diff, gap, n, index in sorted(pairs):
        if n in matches or index in used:
            continue
        matches[n] = index
        used.add(index)
        fx[n] = statement["rows"][index]["out"] - plan["rows"][n - 1]["expense"]["sumAm"]
    matched_labels = collections.Counter(statement["rows"][i]["texts"][0] for i in used if statement["rows"][i]["texts"])
    card_like = {label for label, _ in matched_labels.most_common(2)}
    others = [statement["rows"][i] for i in range(len(statement["rows"])) if i not in used and statement["rows"][i]["out"] > 0]
    # 승인 후 바로 취소된 카드 거래: 같은 금액·같은 내용의 입금이 며칠 안에 있으면 짝지어 뺀다(그룹웨어에도 남지 않는다).
    refunds, cancelled = [row for row in statement["rows"] if row["in"] > 0], []
    for row in list(others):
        back = next((r for r in refunds if r["in"] == row["out"] and r["texts"][1:] == row["texts"][1:]
                     and 0 <= (dt.datetime.strptime(r["date"], "%Y%m%d") - dt.datetime.strptime(row["date"], "%Y%m%d")).days <= slack_days), None)
        if back is not None:
            refunds.remove(back)
            others.remove(row)
            cancelled.append({"date": row["date"], "cancelDate": back["date"], "texts": row["texts"], "amount": row["out"]})
    inflow = refunds
    unmatched_card = [n for n, _ in items if n not in matches]
    unmatched_bank_card = [row for row in others if row["texts"] and row["texts"][0] in card_like]
    transfers = [row for row in others if row not in unmatched_bank_card]
    questions = []
    for row in unmatched_bank_card:
        questions.append(f"통장 {row['date']} {' / '.join(row['texts'])} {row['out']:,}원은 카드 출금으로 보이는데 그룹웨어 카드 거래에 없습니다. 이미 다른 결의에 반영됐는지 확인")
    return {"file": statement["file"], "account": statement["account"], "period": statement["period"],
            "cardMatched": {"count": len(matches), "total": sum(statement["rows"][i]["out"] for i in used)},
            "groupwareCards": {"count": len(items), "total": sum(item["expense"]["sumAm"] for _, item in items)},
            "otherOut": {"count": len(transfers), "total": sum(row["out"] for row in transfers),
                         "labels": dict(collections.Counter(row["texts"][0] if row["texts"] else "" for row in transfers))},
            "fxMatched": [{"row": n, "merchant": plan["rows"][n - 1]["expense"]["trNm"],
                           "approved": plan["rows"][n - 1]["expense"]["sumAm"],
                           "settled": plan["rows"][n - 1]["expense"]["sumAm"] + d, "diff": d,
                           "settledDate": statement["rows"][matches[n]]["date"]} for n, d in sorted(fx.items())],
            "inflow": {"count": len(inflow), "total": sum(row["in"] for row in inflow)},
            "cancelled": cancelled,
            "unmatchedCardRows": unmatched_card, "unmatchedBankCard": [
                {"date": r["date"], "texts": r["texts"], "out": r["out"]} for r in unmatched_bank_card],
            "rowMatches": {str(n): statement["rows"][i]["date"] for n, i in matches.items()},
            "rowCharges": {str(n): {"date": statement["rows"][i]["date"], "amount": statement["rows"][i]["out"]} for n, i in matches.items()},
            "questions": questions}


def apply_bank_basis(plan, bank, statement_path):
    """통장 거래내역서가 기준이다. 통장 출금과 짝지은 행은 출금일을 증빙일자로, 출금액을 금액으로 쓴다
    (해외 결제는 환율 정산으로 승인액과 다르다). 이 달 통장에서 나가지 않은 카드 거래는 이번 결의에서 뺀다."""
    path = Path(statement_path).resolve(strict=True)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    sources = {identity(card): card for card in plan["source"]["cards"]}
    changed, excluded = [], []
    for n, item in enumerate(plan["rows"], 1):
        if item.get("excluded"):
            continue
        row, charge = item["expense"], bank["rowCharges"].get(str(n))
        if charge is None:
            item["excluded"] = f"통장 거래내역서({bank['period']['from']}~{bank['period']['to']})에 출금 없음"
            excluded.append({"row": n, "merchant": row["trNm"], "amount": row["sumAm"], "date": row["cardDt"]})
            continue
        before = (row["issDt"], row["sumAm"])
        row["issDt"] = charge["date"]
        if charge["amount"] != row["sumAm"]:
            if row["vatAm"]:
                raise ExpenseError(f"{n}행은 부가세가 있어 통장 금액으로 바꿀 수 없습니다. 확인이 필요합니다.")
            source = sources[item["identity"]]
            item["amountAdjustment"] = {"originalRemaining": won(source["sunginAm"]) - won(source.get("appSumAm")),
                                        "amount": charge["amount"], "vat": 0, "reason": "통장 거래내역서 출금액 적용",
                                        "evidencePath": str(path), "sha256": sha, "page": 1, "source": "bankStatement"}
            row.update(sumAm=charge["amount"], vatAm=0, supAm=charge["amount"])
        if before != (row["issDt"], row["sumAm"]):
            changed.append({"row": n, "merchant": row["trNm"], "from": {"date": before[0], "amount": before[1]},
                            "to": {"date": row["issDt"], "amount": row["sumAm"]}})
        item["issues"] = ex.row_issues(row, plan["source"])
    bank["appliedFromStatement"], bank["excludedNotWithdrawn"] = changed, excluded
    return changed, excluded


# ---------------------------------------------------------------- 회사 기준(EXPENSE_RULES.md)
# 외부인이 1명이라도 포함된 지출은 사업활동비(회의 식대·음료면 회의비). 대관비는 사업활동비.
# 여비교통비는 MYSC 직원만의 교통·출장 경비. 계정 코드는 고정하지 않고 양식의 용도 이름으로 찾는다.
TRAVEL_WORDS = re.compile(r"항공|택시|버스|렌트|렌터카|비자|기차|철도|KTX|SRT|교통|패스트\s*트랙|숙박|숙소|여행자\s*보험|주차|주유|유류")
VENUE_WORDS = re.compile(r"대관|공간\s*대여|장소\s*대여")
MEETING_WORDS = re.compile(r"회의(비)?\s*(식대|음료|다과|비)|회의\s*식|미팅\s*(식대|음료|다과)")
NOT_PERSON = re.compile(r"^(\d+\s*[급인명박]|취소|재결제|왕복|편도|단가|추가|등|총|\d)|적용|결제")
RULE_PURPOSES = ("여비교통비", "사업활동비", "회의비")


def people_in(memo):
    """적요 괄호 속 사람들. 직원은 이름만(또는 'MYSC 3인'), 외부인은 '소속 이름'·'소속 N인'으로 적는 관례를 따른다."""
    people = []
    for group in re.findall(r"\(([^()]*)\)", memo):
        for part in re.split(r"[,/·]", group):
            part = part.strip()
            if part and not NOT_PERSON.search(part):
                people.append(part)
    return people


def person_kind(text):
    words = text.split()
    if re.match(r"MYSC", text.strip(), re.I):          # 'MYSC 3인'·'MYSC2인'·'MYSC 이름'
        return "internal"
    if len(words) == 1 and re.fullmatch(r"[가-힣]{2,4}", words[0]):
        return "internal"
    if len(words) >= 2:
        return "external"
    return "unknown"


def apply_company_rules(plan):
    """EXPENSE_RULES.md의 용도 기준을 적요에 적용한다. 확실하면 바꾸고, 대상을 알 수 없으면 질문으로 남긴다.
    용도가 여비교통비·사업활동비·회의비(또는 비어 있음)인 행만 본다(접대비 등 다른 계정은 그대로)."""
    names = {str(c["typeNm"]): str(c["typeCd"]) for c in plan["source"]["cashTypes"]}
    codes = {name: names.get(name) for name in RULE_PURPOSES}
    if not all(codes.values()):
        return [], []
    activity, travel, meeting = codes["사업활동비"], codes["여비교통비"], codes["회의비"]
    changed, questions = [], []
    for n, item in enumerate(plan["rows"], 1):
        row = item["expense"]
        if item.get("excluded") or str(row.get("cashCd") or "") not in ("", *codes.values()):
            continue
        memo = row.get("rmkDc") or ""
        people = people_in(memo)
        kinds = {person_kind(p) for p in people}
        target, reason = None, ""
        if VENUE_WORDS.search(memo):
            target, reason = activity, "대관비는 사업활동비(회사 기준)"
        elif "external" in kinds:
            if MEETING_WORDS.search(memo):
                target, reason = meeting, "외부인이 포함된 회의 식대·음료는 회의비(회사 기준)"
            else:
                target, reason = activity, "외부인이 포함된 지출은 사업활동비(회사 기준)"
        elif TRAVEL_WORDS.search(memo):
            if re.search(r"외\s*전체|전원|일행", memo) or not people or "unknown" in kinds:
                questions.append(f"{n}행 {row['trNm']} {row['sumAm']:,}원: 누구의 경비인지 적요로 알 수 없습니다. "
                                 "MYSC 직원만이면 여비교통비, 외부인이 1명이라도 있으면 사업활동비입니다(회사 기준).")
                continue
            target, reason = travel, "MYSC 직원만의 교통·출장 경비는 여비교통비(회사 기준)"
        if target and str(row.get("cashCd") or "") != target:
            before = row.get("cashCd") or ""
            row["cashCd"] = target
            item.setdefault("proposed", {})["cashCd"] = {"value": target, "source": reason}
            item["confirmedFields"] = sorted(set(item.get("confirmedFields", [])) | {"cashCd"})
            item["issues"] = ex.row_issues(row, plan["source"])
            changed.append({"row": n, "merchant": row["trNm"], "from": before, "to": target, "reason": reason})
        elif target:
            # 과거 값과 같아도 회사 기준으로 정해진 용도다. 과거 선택이 갈렸다는 확인 요청으로 막지 않는다.
            item.setdefault("proposed", {})["cashCd"] = {"value": target, "source": reason}
            item["confirmedFields"] = sorted(set(item.get("confirmedFields", [])) | {"cashCd"})
    plan["companyRules"] = {"changed": changed, "questions": questions}
    plan["unresolved"] = [u for u in plan.get("unresolved", []) if "(회사 기준)" not in u] + questions
    return changed, questions


def rules_command(args):
    plan = ex.read_private(args.plan)
    changed, questions = apply_company_rules(plan)
    ex.write_private(args.out, plan)
    names = {str(c["typeCd"]): c["typeNm"] for c in plan["source"]["cashTypes"]}
    print(json.dumps({"changed": [dict(c, **{"from": names.get(c["from"], c["from"]), "to": names.get(c["to"], c["to"])}) for c in changed],
                      "questions": questions}, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- 행 제안

def stem(name):
    """가맹점 이름의 앞부분(Grab* A-XXXX → grab). 같은 업체가 거래마다 꼬리표만 다를 때 쓴다.
    '*' 앞이 있으면 그것, 없으면 첫 단어. 첫 단어가 짧으면(THE·CU 등) 두 단어까지 붙인다."""
    text = str(name or "").strip()
    if "*" in text:
        key = merchant_key(text.split("*", 1)[0])
        return key if len(key) >= 3 else ""
    words = [merchant_key(word) for word in re.split(r"[\s_()\-]+", text) if merchant_key(word)]
    if not words:
        return ""
    key = words[0] if len(words[0]) >= 4 or len(words) == 1 else words[0] + words[1]
    return key if len(key) >= 4 else ""


def project_candidates(transaction, documents):
    exact, loose = [], []
    regnb, key, short = transaction.get("chainRegnb"), merchant_key(transaction.get("chainName") or ""), stem(transaction.get("chainName"))
    for document in documents:
        for row in document["detail"]:
            entry = {"row": row, "linkKey": document["document"]["linkKey"], "date": document["head"].get("isuDt") or ""}
            if (regnb and row.get("regNb") == regnb) or (key and merchant_key(row.get("trNm") or "") == key):
                exact.append(entry)
            elif short and stem(row.get("trNm")) == short:
                loose.append(entry)
    return (exact, "같은 가맹점") if exact else (loose, "가맹점 이름 앞부분 일치") if loose else ([], "")


def shift_month_words(memo, old_month, new_month):
    """적요의 'N월'이 지난 문서의 사용월이면 이번 사용월로 바꾼다(정기 결제 등)."""
    if old_month == new_month:
        return memo
    return re.sub(rf"(?<!\d){old_month}월", f"{new_month}월", memo)


def propose_rows(plan, group, cash_types, projects, month_number, other_documents=()):
    """이 사업 과거 문서에서 같은 가맹점을 찾는다. 없으면 다른 사업 문서에서 용도(계정)만 참고한다.
    적요·프로젝트는 사업마다 달라 다른 사업 문서에서 가져오지 않는다."""
    names = {"cashCd": {r["typeCd"]: r["typeNm"] for r in cash_types}, "pjtCd": {r["pjtCd"]: r["pjtNm"] for r in projects}}
    transactions = {identity(card): card for card in plan["source"]["cards"]}
    for item in plan["rows"]:
        row = item["expense"]
        transaction = transactions[item["identity"]]
        candidates, basis = project_candidates(transaction, group["documents"])
        fields = ("cashCd", "pjtCd", "rmkDc")
        if not candidates and other_documents:
            candidates, basis = project_candidates(transaction, other_documents)
            basis, fields = ("다른 사업 문서의 " + basis if candidates else ""), ("cashCd",)
        item["proposed"], item["historyOptions"] = {}, {}
        for field in ("cashCd", "pjtCd", "rmkDc"):
            row[field] = ""
            if field not in fields:
                item["historyOptions"][field] = []
                continue
            documents = collections.defaultdict(set)
            latest = {}
            for entry in candidates:
                value = str(entry["row"].get(field) or "")
                if value:
                    documents[value].add(entry["linkKey"])
                    latest[value] = max(latest.get(value, ""), entry["date"])
            ranked = sorted(documents, key=lambda v: latest[v], reverse=True)
            if field != "rmkDc":
                # 용도·프로젝트는 가장 많이 쓴 값(같으면 최근 값). 적요는 행사·목적마다 달라 가장 최근 것을 초안으로 쓴다.
                ranked.sort(key=lambda v: -len(documents[v]))
            options = [{"value": v, "count": len(documents[v]), "documents": sorted(documents[v]),
                        "label": names.get(field, {}).get(v, v)} for v in ranked]
            item["historyOptions"][field] = options[:6]
            if options:
                value = options[0]["value"]
                if field == "rmkDc":
                    source_month = int(latest[value][4:6]) if latest[value] else month_number
                    value = shift_month_words(value, source_month, month_number)
                row[field] = value
                item["proposed"][field] = {"value": value, "basis": f"과거 승인 1216 문서({basis}) {options[0]['count']}건",
                                           "sourceDocuments": options[0]["documents"]}
        if not row["pjtCd"]:
            row["pjtCd"] = group["pjtCd"]
            item["proposed"]["pjtCd"] = {"value": group["pjtCd"], "basis": "이 사업 과거 문서의 프로젝트"}
            item["historyOptions"]["pjtCd"] = []
        item["candidateCount"] = len(candidates)
        item["matchBasis"] = basis or "과거 이력 없음"


def budget_dept(group):
    """이 사업 가장 최근 문서의 행 사용부서(예산 부서). 작성자 부서와 다를 수 있다."""
    latest = group["documents"][-1]
    counts = collections.Counter((str(row.get("deptCd") or ""), row.get("deptNm") or "") for row in latest["detail"] if row.get("deptCd"))
    if not counts:
        return None
    (code, name), _ = counts.most_common(1)[0]
    return {"deptCd": code, "deptNm": name, "source": latest["head"].get("docTitle")}


def apply_budget_dept(plan, group):
    """행 사용부서와 머리 프로젝트를 이 사업 과거 문서대로 맞춘다. 비어 있거나 작성자 부서이면 편집 화면 저장이 막힐 수 있다."""
    plan["head"].update(pjtCd=group["pjtCd"], pjtNm=group["pjtNm"])
    dept = budget_dept(group)
    if dept:
        for item in plan["rows"]:
            item["expense"].update(deptCd=dept["deptCd"], deptNm=dept["deptNm"])
            item["proposed"]["deptCd"] = {"value": dept["deptCd"], "basis": f"이 사업 최근 문서({dept['source']})의 행 사용부서"}
    return dept


# ---------------------------------------------------------------- 명령

def history_and_groups(client, end, months):
    start = months_before(end, months)
    history = client.history(start, end, FORM_ID)
    return history, group_projects(history)


def project_summary(group, cards):
    by_code = {card["cardCd"]: card["cardNm"] for card in cards}
    latest = group["documents"][-1]
    return {"pjtCd": group["pjtCd"], "pjtNm": group["pjtNm"], "documents": len(group["documents"]),
            "latestTitle": latest["head"].get("docTitle"), "latestAccountingDate": latest["head"].get("isuDt"),
            "cards": sorted(by_code[code] for code in group["cardCodes"] if code in by_code),
            "retiredCards": sum(code not in by_code for code in group["cardCodes"])}


def projects_command(args):
    client = ex.Client()
    end = dt.datetime.now(KST).strftime("%Y%m%d")
    _, groups = history_and_groups(client, end, args.months)
    cards = client.card_list(months_before(end, 1), end)
    print(json.dumps({"months": args.months, "projects": [project_summary(g, cards) for g in groups.values()]},
                     ensure_ascii=False, indent=2))


def choose_project(client, groups, hint, statement, labels):
    if hint:
        folded = hint.casefold().replace(" ", "")
        hits = [g for g in groups.values() if folded in (g["pjtCd"] + g["pjtNm"] + g["documents"][-1]["head"].get("docTitle", "")).casefold().replace(" ", "")]
        if len(hits) == 1:
            return hits[0], f"'{hint}'와 일치하는 사업"
        raise ExpenseError(f"'{hint}'에 맞는 사업이 {len(hits)}개입니다. projects로 목록을 보고 더 정확히 지정하세요.")
    if statement and statement.get("account"):
        account_label = next((item["label"] for item in labels if "계좌" in item["label"]), None)
        hits = []
        for group in groups.values():
            body = document_contents(client, group["documents"][-1]["document"]["linkKey"])
            group["latestBody"] = body
            value = digits(body_fields(labels, body["contents"]).get(account_label, "")) if account_label else ""
            if value and value == statement["account"]:
                hits.append(group)
        if len(hits) == 1:
            return hits[0], "통장 계좌번호가 이 사업의 지난 문서 계좌와 같음"
    return None, ""


def prepare(args):
    client = ex.Client()
    start, end = month_range(args.month)
    statement = read_bank_statement(args.statement) if args.statement else None
    if statement and (statement["period"]["from"][:6] != start[:6] or statement["period"]["to"][:6] != start[:6]):
        raise ExpenseError(f"통장 거래내역 기간({statement['period']['from']}~{statement['period']['to']})이 사용월과 다릅니다.")
    history, groups = history_and_groups(client, end, args.months)
    if not groups:
        raise ExpenseError(f"최근 {args.months}개월 승인된 1216 문서가 없습니다. --months를 늘리거나 첫 문서는 그룹웨어에서 직접 작성하세요.")
    template = ex.eap_init(client, FORM_ID)
    labels = template_labels(template.get("mainhtml"))
    group, reason = choose_project(client, groups, args.project, statement, labels)
    if group is None:
        cards = client.card_list(start, end)
        print(json.dumps({"needsChoice": "project", "message": "사업을 하나로 정할 수 없습니다. 목록에서 고르게 한 뒤 --project로 다시 실행하세요.",
                          "projects": [project_summary(g, cards) for g in groups.values()]}, ensure_ascii=False, indent=2))
        raise ExpenseError("사업 선택 필요")
    cards = client.card_list(start, end)
    names = sorted({card["cardNm"] for card in cards if card["cardCd"] in group["cardCodes"]})
    if not names:
        raise ExpenseError("이 사업의 과거 문서에 쓰인 카드가 현재 카드 목록에 없습니다. 카드를 확인하세요.")
    snapshot = ex.collect(client, start, end, FORM_ID, names, end, history=history)
    plan = ex.make_plan(snapshot)
    latest = group["documents"][-1]
    body = group.get("latestBody") or document_contents(client, latest["document"]["linkKey"])
    fields = body_fields(labels, body["contents"])
    title = period_title(latest["head"].get("docTitle") or "", start, end)
    rule = pay_date_rule(group["documents"])
    plan["head"].update(docTitle=title or "", isuDt=end)
    plan["dateChoice"] = {"accountingDate": end, "payDate": end if rule["rule"] == "month-end" else "",
                          "source": f"이 사업 과거 문서 {rule['documents']}건 중 {rule['sameAsAccounting']}건이 지급요청일=회계처리일(말일)"}
    others = [d for g in groups.values() if g is not group for d in g["documents"]]
    propose_rows(plan, group, snapshot["cashTypes"], snapshot["projects"], int(start[4:6]), others)
    dept = apply_budget_dept(plan, group)
    for item in plan["rows"]:
        item["expense"]["payDt"] = plan["dateChoice"]["payDate"]
        item["issues"] = ex.row_issues(item["expense"], plan["source"])
    plan["native"] = {"wrap": "divInterJson" in body["contents"], "fields": fields,
                      "source": {"docNo": body.get("docNo"), "title": latest["head"].get("docTitle")}}
    plan["prepaid"] = {"project": {"pjtCd": group["pjtCd"], "pjtNm": group["pjtNm"], "reason": reason, "dept": dept},
                       "historyMonths": args.months, "historyDocuments": len(group["documents"]),
                       "titleSource": latest["head"].get("docTitle"), "cards": names}
    unresolved = []
    if not title:
        unresolved.append("지난 문서 제목에서 사용기간 표기를 찾지 못했습니다. 제목을 확인해 주세요.")
    if not plan["dateChoice"]["payDate"]:
        unresolved.append("과거 문서의 지급요청일 규칙이 하나로 정해지지 않습니다. 지급요청일을 확인해 주세요.")
    period_key = re.sub(r"\(.*?\)", "", title or "")
    for document in all_documents(client, start, dt.datetime.now(KST).strftime("%Y%m%d")):
        if (str(document.get("isuDt")) == end and period_key and re.sub(r"\(.*?\)", "", document.get("docTitle") or "") == period_key
                and str(document.get("approState")) != "-3"):
            unresolved.append(f"같은 달 같은 사업 문서가 이미 있습니다(상태 {document.get('approState')}): {document.get('docTitle')}. 새로 만들지 확인")
    if statement:
        plan["bankStatement"] = reconcile_bank(plan, statement)
        plan["attachments"] = [str(Path(args.statement).resolve())]     # 예금거래내역서는 문서에 첨부한다
        apply_bank_basis(plan, plan["bankStatement"], args.statement)
        if any(item.get("amountAdjustment") for item in plan["rows"]) and not any(
                rule.get("ctrCd") == "68" and rule.get("useYn") == "1"
                for rule in plan["source"].get("dateRules", {}).get("syscfg", [])):
            unresolved.append("그룹웨어 설정상 카드 금액 수정이 막혀 있어 통장 출금액으로 바꾼 행을 저장할 수 없습니다. 경영기획팀 확인 필요")
        if statement["account"] and digits(fields.get(next((i["label"] for i in labels if "계좌" in i["label"]), ""), "")) not in ("", statement["account"]):
            unresolved.append("통장 거래내역 계좌번호가 이 사업의 지난 문서 계좌와 다릅니다. 통장 파일 또는 사업을 확인")
        unresolved.extend(plan["bankStatement"]["questions"])
    plan["unresolved"] = unresolved
    apply_company_rules(plan)
    ex.write_private(args.out, plan)
    review_path = str(Path(args.out).with_suffix(".review.html"))
    ex.write_private_text(review_path, ex.review_html(plan))
    print(json.dumps(summary(plan, args.out, review_path), ensure_ascii=False, indent=2))


def summary(plan, path, review_path):
    info = ex.inspect_plan(plan)
    bank = plan.get("bankStatement")
    return {"plan": path, "review": review_path, "title": plan["head"]["docTitle"],
            "project": plan["prepaid"]["project"], "accountingDate": plan["head"]["isuDt"],
            "payDate": plan["dateChoice"]["payDate"], "dateBasis": plan["dateChoice"]["source"],
            "cards": plan["prepaid"]["cards"], "count": info["count"], "total": info["total"],
            "filledFromHistory": info["filledFromHistory"],
            "bodyFields": {k: ("•••" + digits(v)[-4:] if "계좌" in k and digits(v) else v) for k, v in plan["native"]["fields"].items()},
            "bodySource": plan["native"]["source"],
            "bank": None if not bank else {k: bank[k] for k in ("cardMatched", "groupwareCards", "fxMatched", "appliedFromStatement", "excludedNotWithdrawn", "otherOut", "inflow", "cancelled")},
            "rows": [{"row": n, "date": item["expense"]["cardDt"], "merchant": item["expense"]["trNm"],
                      "amount": item["expense"]["sumAm"], "purpose": item["expense"].get("cashNm") or item["expense"]["cashCd"],
                      "memo": item["expense"]["rmkDc"], "basis": item.get("matchBasis")}
                     for n, item in enumerate(plan["rows"], 1) if not item.get("excluded")],
            "askGroups": ask_groups(plan, info["questions"]),
            "questions": info["questions"]}


def ask_groups(plan, questions):
    """질문을 가맹점(이름 앞부분)별로 묶는다. 같은 가맹점은 한 줄로 묻는다."""
    rows = {}
    for question in questions:
        if question.get("row"):
            rows.setdefault(question["row"], set()).add(question.get("field") or question["message"])
    groups = {}
    for number, kinds in sorted(rows.items()):
        row = plan["rows"][number - 1]["expense"]
        key = stem(row["trNm"]) or merchant_key(row["trNm"])
        group = groups.setdefault(key, {"merchant": row["trNm"], "rows": [], "total": 0, "asks": set(),
                                        "current": {"purpose": row.get("cashNm") or row.get("cashCd"), "memo": row.get("rmkDc")}})
        group["rows"].append(number)
        group["total"] += row["sumAm"]
        group["asks"] |= kinds
    return [dict(group, asks=sorted(group["asks"])) for group in groups.values()]


TRIP_FORM = "1199"          # 출장계획서(출장 신청서) 양식
TRIP_WORD = re.compile(r"(?:(\d{1,2})월\s*)?([가-힣A-Za-z]{2,10}(?:-[가-힣A-Za-z]{2,10})?)\s*출장")
TRIP_SKIP = {"해외", "국내", "출장", "현지", "이번", "지난"}


def trip_mentions(plan):
    """적요에 나온 출장(예: '11월 베트남 출장')을 장소별로 모은다. 장소 = '출장' 앞 낱말."""
    trips = collections.OrderedDict()
    for n, item in enumerate(plan["rows"], 1):
        if item.get("excluded"):
            continue
        for match in TRIP_WORD.finditer(item["expense"].get("rmkDc") or ""):
            place = match[2]
            if place in TRIP_SKIP:
                continue
            trip = trips.setdefault(place, {"place": place, "rows": [], "total": 0})
            trip["rows"].append(n)
            trip["total"] += item["expense"]["sumAm"]
    return list(trips.values())


def trip_candidates(client, trips, month, project_words=(), months_before=4):
    """출장계획서(1199) 중 제목에 장소(또는 사업 이름)가 있는 문서를 찾는다. 사용월에 가까운 것부터."""
    start, end = month_range(month)
    begin = months_before_date(start, months_before)
    documents, page = [], 1
    while True:
        result = client.post("/eap/eap110A46", {"page": str(page), "pageSize": "100", "sfrDt": f"{begin[:4]}-{begin[4:6]}-{begin[6:]}",
                             "stoDt": f"{end[:4]}-{end[4:6]}-{end[6:]}", "sDocTp": "", "sTitle": "출장", "sContents": "",
                             "sUserNm": "", "sDocNo": "", "menuId": "", "docId": None}) or {}
        rows = result.get("list") or []
        documents += [row for row in rows if str(row.get("FORM_ID")) == TRIP_FORM]
        if len(rows) < 100:
            break
        page += 1
    month_number = int(start[4:6])
    for trip in trips:
        words = [w for w in re.split(r"-", trip["place"]) if w]
        found = []
        for row in documents:
            title = row.get("DOC_TITLE") or ""
            place_hit = any(word in title for word in words)
            project_hit = any(word and word in title for word in project_words)
            if not (place_hit or project_hit):
                continue
            months = {int(m) for m in re.findall(r"(?<!\d)(\d{1,2})[./]\s*\d{1,2}", title)} | {int(m) for m in re.findall(r"(\d{1,2})월", title)}
            found.append({"docId": row["DOC_ID"], "docNo": row.get("DOC_NO"), "title": title, "drafter": row.get("USER_NM"),
                          "reportedAt": (row.get("REP_DT") or "")[:10], "placeMatch": place_hit, "projectMatch": project_hit,
                          "sameMonth": month_number in months,
                          # 제목 앞 [사업명]이 이 사업이 아니면 다른 사업 출장일 가능성이 높다
                          "otherProject": bool(re.match(r"\s*\[[^\]]+\]", title)) and not project_hit})
        found.sort(key=lambda c: (c["otherProject"], not (c["placeMatch"] and c["sameMonth"]), not c["sameMonth"],
                                  not c["placeMatch"], [-ord(ch) for ch in c["reportedAt"]]))
        trip["candidates"] = found[:8]
    return trips


def months_before_date(day, count):
    year, month = int(day[:4]), int(day[4:6]) - count
    while month < 1:
        year, month = year - 1, month + 12
    return f"{year:04d}{month:02d}01"


def trips_command(args):
    plan = ex.read_private(args.plan)
    month = plan.get("prepaid", {}).get("month") or plan["head"]["isuDt"][:4] + "-" + plan["head"]["isuDt"][4:6]
    if args.pick:
        chosen = []
        for value in args.pick:
            doc_id = int(value)
            known = {c["docId"]: c for t in plan.get("tripCandidates", []) for c in t["candidates"]}
            if doc_id not in known:
                raise ExpenseError(f"{doc_id}는 출장계획서 후보에 없습니다. 먼저 trips로 후보를 조회하세요.")
            chosen.append({key: known[doc_id][key] for key in ("docId", "docNo", "title")})
        plan["references"] = chosen
        ex.write_private(args.out, plan)
        print(json.dumps({"references": chosen}, ensure_ascii=False, indent=2))
        return
    project = plan.get("prepaid", {}).get("project", {}).get("pjtNm") or ""
    words = [w for w in re.split(r"[\s_]+", re.sub(r"^D_", "", project)) if len(w) >= 3]
    trips = trip_candidates(ex.Client(), trip_mentions(plan), month, words)
    plan["tripCandidates"] = trips
    ex.write_private(args.out, plan)
    print(json.dumps({"trips": trips}, ensure_ascii=False, indent=2))


def column_index(letter):
    index = 0
    for char in letter.strip().upper():
        if not "A" <= char <= "Z":
            raise ExpenseError(f"열 이름은 A, R, AB 같은 글자로 지정하세요: {letter}")
        index = index * 26 + ord(char) - 64
    return index - 1


def read_budget_sheet(path, memo_column="", tab=""):
    """사업비 관리 시트 사용내역(통장내역 기준). 머리글 이름으로 통장 거래일·통장 금액·상세 적요 열을 찾는다.
    memo_column(R 등)을 주면 적요는 그 열을 쓴다."""
    table = table_from_file(path, tab)
    for top, header in enumerate(table):
        # 머리글 위 안내 문단에도 같은 낱말이 있어 짧은 칸만 머리글로 본다.
        # 머리글이 두 줄로 나뉜 시트(금액은 위 줄, 거래일·적요는 아래 줄)도 있어 바로 위 줄과 합쳐 본다.
        above = table[top - 1] if top else []
        width = max(len(header), len(above))
        cells = [(above[i] if i < len(above) else "", header[i] if i < len(header) else "") for i in range(width)]
        own = [re.sub(r"\s+", "", c) if len(c) <= 60 else "" for _, c in cells]        # 이 줄만
        flat = [re.sub(r"\s+", "", "".join(c for c in pair if len(c) <= 60)) for pair in cells]
        date = next((i for i, h in enumerate(own) if "통장" in h and "거래일" in h), None)  # 거래일은 데이터 바로 위 줄
        amount = next((i for i, h in enumerate(flat) if "통장에찍힌" in h), None)
        memo = next((i for i, h in enumerate(flat) if "상세적요" in h), None)
        if date is not None and amount is not None:
            break
    else:
        raise ExpenseError("시트에서 '통장 실제 입출금 거래일'·'통장에 찍힌 입/출금액' 머리글을 찾지 못했습니다.")
    if memo_column:
        memo = column_index(memo_column)
    if memo is None:
        raise ExpenseError("상세 적요 열을 찾지 못했습니다. --column 으로 열 글자를 지정하세요.")
    rows = []
    for line, row in enumerate(table[top + 1:], top + 2):
        cells = row + [""] * (max(date, amount, memo) + 1 - len(row))
        try:
            value = number(cells[amount])
        except ExpenseError:
            continue                      # 합계·안내 줄
        day = parse_day(cells[date])
        if day and value:
            rows.append({"line": line, "date": day, "amount": value, "memo": cells[memo].strip()})
    return {"file": str(path), "memoColumn": memo_column.upper() or None, "rows": rows}


def apply_sheet_memos(plan, sheet):
    """결의 행(통장 출금일·금액 기준)과 시트 행을 날짜·금액으로 1:1 맞춰 시트 적요를 그대로 넣는다.
    시트에서 한 출금을 여러 줄로 나눠 적은 경우(같은 날 2~3줄 합 = 출금액)는 넣지 않고 묻는다."""
    label = f"사업비 관리 시트 {sheet['memoColumn'] or '상세 적요'}열"
    used, applied, splits, missing = set(), [], [], []
    items = [(n, item) for n, item in enumerate(plan["rows"], 1) if not item.get("excluded")]

    def record(n, item, match, note=""):
        row = item["expense"]
        row["rmkDc"] = match["memo"]
        item["proposed"]["rmkDc"] = {"value": match["memo"], "source": f"{label} {match['line']}행" + (f" · {note}" if note else "")}
        item["confirmedFields"] = sorted(set(item.get("confirmedFields", [])) | {"rmkDc"})
        item["sheetMatch"] = {"line": match["line"], "memo": match["memo"], **({"note": note} if note else {})}
        item["issues"] = ex.row_issues(row, plan["source"])
        applied.append({"row": n, "line": match["line"], "memo": match["memo"], **({"note": note} if note else {})})

    for n, item in items:
        row = item["expense"]
        match = next((r for r in sheet["rows"] if r["line"] not in used and r["date"] == row["issDt"]
                      and r["amount"] == row["sumAm"] and r["memo"]), None)
        if match is None:
            continue
        used.add(match["line"])
        record(n, item, match)
    # 같은 날이 없으면 7일 안의 같은 금액 한 줄(시트 거래일을 통장과 다르게 적은 경우). 날짜는 통장 그대로.
    for n, item in items:
        row = item["expense"]
        if any(a["row"] == n for a in applied):
            continue
        near = [r for r in sheet["rows"] if r["line"] not in used and r["amount"] == row["sumAm"] and r["memo"]
                and abs((dt.datetime.strptime(r["date"], "%Y%m%d") - dt.datetime.strptime(row["issDt"], "%Y%m%d")).days) <= 7]
        if len(near) == 1:
            used.add(near[0]["line"])
            record(n, item, near[0], note=f"시트 거래일 {near[0]['date']}(통장 {row['issDt']})")
    done = {a["row"] for a in applied}
    for n, item in items:
        if n in done:
            continue
        row = item["expense"]
        same_day = [r for r in sheet["rows"] if r["line"] not in used and r["date"] == row["issDt"] and r["memo"]]
        found = [list(combo) for size in (2, 3) for combo in itertools.combinations(same_day, size)
                 if sum(r["amount"] for r in combo) == row["sumAm"]]
        if len(found) == 1:
            splits.append({"row": n, "merchant": row["trNm"], "amount": row["sumAm"],
                           "parts": [{"line": r["line"], "amount": r["amount"], "memo": r["memo"]} for r in found[0]]})
            used.update(r["line"] for r in found[0])
        else:
            missing.append({"row": n, "merchant": row["trNm"], "date": row["issDt"], "amount": row["sumAm"]})
    plan["sheetMemos"] = {"file": sheet["file"], "applied": applied, "splits": splits, "missing": missing}
    return plan["sheetMemos"]


def sheet_command(args):
    plan = ex.read_private(args.plan)
    result = apply_sheet_memos(plan, read_budget_sheet(args.sheet, args.column or "", args.tab or ""))
    rule_changes, rule_questions = apply_company_rules(plan)      # 적요가 바뀌었으니 용도 기준을 다시 적용
    ex.write_private(args.out, plan)
    long_memos = [a for a in result["applied"] if len(a["memo"]) > 80]
    print(json.dumps({"applied": len(result["applied"]), "splits": result["splits"], "missing": result["missing"],
                      "companyRules": {"changed": rule_changes, "questions": rule_questions},
                      "over80": long_memos,
                      "stillAsk": [{"row": n, "merchant": i["expense"]["trNm"], "issues": i["issues"]}
                                   for n, i in enumerate(plan["rows"], 1) if not i.get("excluded") and i.get("issues")]},
                     ensure_ascii=False, indent=2))


def confirm(args):
    plan = ex.read_private(args.plan)
    unresolved = plan.get("unresolved", [])
    if not 1 <= args.index <= len(unresolved) or not args.reason.strip():
        raise ExpenseError("확인할 항목 번호와 사용자 답(사유)을 지정하세요.")
    message = unresolved.pop(args.index - 1)
    plan.setdefault("confirmed", []).append({"message": message, "reason": args.reason})
    ex.write_private(args.out, plan)
    print(json.dumps({"confirmed": message, "remaining": unresolved}, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description="선급비용 상계(사업용 체크카드 1216) 검토안. 저장은 expense.py check·draft.")
    commands = parser.add_subparsers(required=True)
    command = commands.add_parser("projects", help="과거 승인 1216 문서로 사업·카드·최근 제목 목록")
    command.add_argument("--months", type=int, default=12)
    command.set_defaults(run=projects_command)
    command = commands.add_parser("prepare", help="사용월·사업의 검토안 생성(과거 기록으로 채우고 모르는 것만 질문)")
    command.add_argument("--month", required=True, help="YYYY-MM")
    command.add_argument("--statement", help="사업비 통장 거래내역 파일(xls·xlsx·csv)")
    command.add_argument("--project", help="사업 이름 일부. 통장 파일로 정해지면 생략")
    command.add_argument("--months", type=int, default=12, help="조회할 과거 기간(개월)")
    command.add_argument("--out", required=True)
    command.set_defaults(run=prepare)
    command = commands.add_parser("sheet", help="사업비 관리 시트 사용내역의 상세 적요를 날짜·금액으로 맞춰 그대로 넣음")
    command.add_argument("plan")
    command.add_argument("--sheet", required=True, help="사용내역(통장내역 기준) 탭 csv·xlsx")
    command.add_argument("--column", help="적요 열 글자(예: R). 생략하면 '상세 적요' 머리글")
    command.add_argument("--tab", help="엑셀 파일의 탭 이름(일부). 생략하면 첫 탭")
    command.add_argument("--out", required=True)
    command.set_defaults(run=sheet_command)
    command = commands.add_parser("trips", help="적요의 출장을 찾아 출장계획서(1199) 참조문서 후보 조회 / --pick으로 선택")
    command.add_argument("plan")
    command.add_argument("--pick", action="append", help="참조문서로 붙일 출장계획서 docId(반복)")
    command.add_argument("--out", required=True)
    command.set_defaults(run=trips_command)
    command = commands.add_parser("rules", help="회사 기준(EXPENSE_RULES.md) 용도 규칙 다시 적용: 외부인 교통·대관비 → 사업활동비")
    command.add_argument("plan")
    command.add_argument("--out", required=True)
    command.set_defaults(run=rules_command)
    command = commands.add_parser("confirm", help="확인 항목(unresolved)에 대한 사용자 답을 기록하고 목록에서 뺌")
    command.add_argument("plan")
    command.add_argument("--index", type=int, required=True)
    command.add_argument("--reason", required=True)
    command.add_argument("--out", required=True)
    command.set_defaults(run=confirm)
    args = parser.parse_args()
    try:
        args.run(args)
    except (ExpenseError, OSError, ValueError, KeyError) as error:
        print(f"오류: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
