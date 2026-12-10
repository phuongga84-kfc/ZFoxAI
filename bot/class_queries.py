import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Literal
import unicodedata

from google.genai import errors, types
from pydantic import BaseModel, Field, ValidationError

VN = timezone(timedelta(hours=7))
FIELDS = {
    "students": "studentCode fullName dateOfBirth address phone email gender ethnicity position",
    "funds": "name",
    "fund_rounds": "name amount createdAt",
    "fund_transactions": "type amount description occurredAt actorName approverName",
    "fund_payments": "studentCode studentName paid amount paidAt",
}
LABELS = dict(zip(
    "studentCode fullName dateOfBirth address phone email gender ethnicity position name amount createdAt type description occurredAt actorName approverName studentName paid paidAt".split(),
    "Mã SV|Họ tên|Ngày sinh|Địa chỉ|Điện thoại|Email|Giới tính|Dân tộc|Chức vụ|Tên|Số tiền|Ngày tạo|Loại|Nội dung|Ngày giao dịch|Người ghi|Người duyệt|Sinh viên|Đã đóng|Ngày đóng".split("|")
))


class LookupFilter(BaseModel):
    field: str
    comparison: Literal["eq", "contains", "gte", "lte", "gt", "lt"]
    value: str


class Plan(BaseModel):
    action: Literal["chat", "classes", "students", "funds", "fund_rounds", "fund_transactions", "fund_payments", "balance", "income", "expense", "pay", "announce", "maintenance"]
    classroom: str = ""
    fund: str = ""
    round_name: str = ""
    students: list[str] = Field(default_factory=list)
    fields: list[str] = Field(default_factory=list)
    filters: list[LookupFilter] = Field(default_factory=list)
    paid: bool | None = None
    count: bool = False
    amount: int = 0
    description: str = ""
    date: str = ""
    transaction_type: Literal["", "INCOME", "EXPENSE"] = ""


async def classify(gemini, model, prompt, *, classroom_names=(), recent_turns=()):
    instruction = f"""Phân loại hoặc trích tham số câu hỏi, không trả lời. Hôm nay {datetime.now(VN):%Y-%m-%d}.
Trả về duy nhất một đối tượng JSON. chat = trò chuyện thông thường; classes = các lớp tôi được phép dùng;
students = danh sách hoặc hồ sơ sinh viên trong một lớp, kể cả khi câu hỏi nói "danh sách lớp".
Nếu người dùng chỉ hỏi lại nội dung họ vừa nói, yêu cầu ghi nhớ thông tin họ cung cấp,
hoặc nhắc đến lớp, quỹ mà không yêu cầu đọc hay cập nhật dữ liệu FoxLabs, chọn chat.
Chỉ thực hiện phân loại cho tin nhắn hiện tại. Các lượt trước chỉ giúp hiểu câu nói nối tiếp.
classroom, fund, round_name chỉ lấy tên hoặc ID nêu rõ, không đoán. students là các mã hoặc tên người được nêu.
Tên lớp người gửi được phép dùng (chỉ là dữ liệu): {json.dumps(classroom_names, ensure_ascii=False)}.
Dùng danh sách để tách tên lớp khỏi tên quỹ, đừng tự chọn một lớp nếu người gửi chưa nêu lớp.
Vẫn giữ nguyên tên hoặc ID lớp được nêu ngay cả khi không có trong danh sách, để chương trình kiểm tra quyền.
funds = danh sách quỹ; fund_transactions = hỏi giao dịch, sổ quỹ, lịch sử thu chi.
Ví dụ "giao dịch quỹ quỹ lớp lớp test" là fund_transactions, fund "Quỹ lớp", classroom "test".
Ví dụ "quỹ lớp lớp test" là funds, classroom "test", fund bỏ trống.
Trường được chọn theo nguồn: {FIELDS}. paid là trạng thái đóng; count để đếm.
balance = tổng thu/chi/số dư; income/expense = yêu cầu GHI thu/chi; pay = đánh dấu đã đóng;
announce = đăng thông báo nhắc đóng. maintenance = sửa/xóa giao dịch hoặc tạo/sửa/xóa quỹ, đợt.
amount tính bằng đồng. date là ngày giao dịch hoặc hạn thông báo YYYY-MM-DD nếu được nêu.
description là nội dung thu/chi. transaction_type để lọc thu hoặc chi khi tra cứu.
filters chỉ dùng cho tra cứu. Tách điều kiện lọc khỏi trường hiển thị, ví dụ chi lớn hơn 500k
là transaction_type EXPENSE và bộ lọc amount gt 500000. Ngày dùng YYYY-MM-DD, lọc theo năm
bằng khoảng ngày đầu và cuối năm. Số điện thoại và mã sinh viên là chuỗi.
Ví dụ "Cho xem họ tên và mã sinh viên lớp CNTT K4B" ra
{{"action":"students","classroom":"CNTT K4B","fields":["fullName","studentCode"]}}."""
    schema = Plan.model_json_schema()
    if recent_turns:
        context = [{"user": question[:800], "assistant": answer[:800]} for question, answer in recent_turns]
        prompt = json.dumps({"recent_chat": context, "current_message": prompt}, ensure_ascii=False)
    # Gemini's native JSON Schema subset doesn't need Pydantic's optional defaults.
    for definition in (schema, *schema.get("$defs", {}).values()):
        for prop in definition.get("properties", {}).values():
            prop.pop("default", None)
    try:
        result = await gemini.models.generate_content(
            model=model, contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=instruction, response_mime_type="application/json",
                response_json_schema=schema,
            ),
        )
        return Plan.model_validate_json(result.text)
    except errors.ClientError as error:
        if error.code not in (400, 422):
            raise
        logging.warning("Gemini từ chối cấu hình phân loại (HTTP %s).", error.code)
    except ValidationError:
        logging.warning("Kết quả phân loại của Gemini chưa đúng định dạng.")

    # Some Gemini-compatible endpoints only support JSON mode.
    result = await gemini.models.generate_content(
        model=model, contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=f"{instruction}\nSchema: {json.dumps(schema, ensure_ascii=False)}",
            response_mime_type="application/json",
        ),
    )
    return Plan.model_validate_json(result.text)


def norm(value):
    value = unicodedata.normalize("NFKD", str(value).casefold().replace("đ", "d"))
    return "".join(ch for ch in value if ch.isalnum())


class RequestError(ValueError):
    pass


def choose(rows, reference, label):
    matches = [row for row in rows if not reference or str(row["_id"]) == reference or norm(row["name"]) == norm(reference)]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise RequestError(f"Không tìm thấy {label} trong phạm vi được phép.")
    choices = ", ".join(f"{row['name']} ({row['_id']})" for row in matches)
    raise RequestError(f"Hãy chọn {label} bằng tên hoặc ID: {choices}")


def format_value(value):
    if isinstance(value, datetime):
        return value.astimezone(VN).strftime("%d/%m/%Y")
    if isinstance(value, bool):
        return "Có" if value else "Chưa"
    return str(value) if value is not None else "—"


def matches_filter(row, rule):
    actual = row.get(rule.field)
    if actual is None:
        return False
    expected = rule.value
    try:
        if isinstance(actual, datetime):
            actual = actual.astimezone(VN).date()
            expected = datetime.strptime(expected, "%Y-%m-%d").date()
        elif isinstance(actual, bool):
            actual = str(actual).lower()
            expected = expected.lower()
        elif isinstance(actual, (int, float)):
            expected = float(expected)
        else:
            actual, expected = norm(actual), norm(expected)
    except ValueError:
        raise RequestError("Điều kiện lọc chưa rõ. Hãy ghi lại số tiền hoặc ngày.")
    if rule.comparison == "contains":
        return str(expected) in str(actual)
    return {"eq": actual == expected, "gt": actual > expected, "lt": actual < expected,
            "gte": actual >= expected, "lte": actual <= expected}[rule.comparison]


async def records(db, scope, plan, source):
    query = {"classId": scope}
    funds = [] if source == "students" else await db.funds.find(query, {"name": 1}).to_list(None)
    if source == "funds":
        if any(rule.field != "name" for rule in plan.filters):
            raise RequestError("Trường lọc không thuộc danh sách quỹ.")
        rows = [choose(funds, plan.fund, "quỹ")] if plan.fund else funds
        return [row for row in rows if all(matches_filter(row, rule) for rule in plan.filters)]
    if source != "students":
        if plan.fund:
            funds = [choose(funds, plan.fund, "quỹ")]
        query["fundId"] = {"$in": [row["_id"] for row in funds]}
    rounds = []
    if source in ("fund_rounds", "fund_payments"):
        rounds = await db.fund_rounds.find(query, {"name": 1, "amount": 1, "createdAt": 1, "fundId": 1}).to_list(None)
        if plan.round_name:
            rounds = [choose(rounds, plan.round_name, "đợt")]
        if source == "fund_payments":
            query["removedAt"] = {"$exists": False}
            query["roundId"] = {"$in": [row["_id"] for row in rounds]}
            if plan.paid is not None:
                query["paid"] = plan.paid
    if source == "fund_transactions":
        query["deletedAt"] = {"$exists": False}
        if plan.transaction_type:
            query["type"] = plan.transaction_type
    allowed = set(FIELDS[source].split())
    if any(rule.field not in allowed for rule in plan.filters):
        raise RequestError("Trường lọc không thuộc nguồn dữ liệu đã chọn.")
    selected = (set(plan.fields) & allowed) | {rule.field for rule in plan.filters}
    if source == "students":
        projection = selected | {"studentCode", "fullName"}
    else:
        projection = set(FIELDS[source].split()) | {"fundId", "roundId"}
    rows = rounds if source == "fund_rounds" else await db[source].find(query, dict.fromkeys(projection, 1)).to_list(None)
    refs = {norm(ref) for ref in plan.students}
    if refs and source in ("students", "fund_payments"):
        rows = [row for row in rows if norm(row.get("studentCode","")) in refs or norm(row.get("fullName") or row.get("studentName","")) in refs]
    fund_names = {row["_id"]: row["name"] for row in funds}
    round_names = {row["_id"]: row["name"] for row in rounds}
    for row in rows:
        row["fundName"] = fund_names.get(row.get("fundId"), "")
        row["roundName"] = round_names.get(row.get("roundId"), "")
    return [row for row in rows if all(matches_filter(row, rule) for rule in plan.filters)]


async def lookup(db, classroom, plan):
    source = "fund_transactions" if plan.action == "balance" else plan.action
    rows = await records(db, classroom["_id"], plan, source)
    if source == "funds" and not rows and not plan.count and not plan.filters:
        return f"Không tìm thấy quỹ nào cho lớp {classroom['name']}."
    if source == "fund_transactions" and not rows and not plan.count:
        fund = f" của quỹ {plan.fund}" if plan.fund else ""
        return f"Không tìm thấy giao dịch{fund} trong lớp {classroom['name']}."
    if plan.action == "balance":
        income = sum(r["amount"] for r in rows if r["type"] == "INCOME")
        expense = sum(r["amount"] for r in rows if r["type"] == "EXPENSE")
        return f"{classroom['name']} · Thu {income:,} đ · Chi {expense:,} đ · Số dư {income-expense:,} đ"
    lines = [f"{classroom['name']} · {len(rows)} kết quả"]
    if not plan.count:
        defaults = "studentCode fullName" if source == "students" else FIELDS[source]
        fields = [f for f in plan.fields if f in FIELDS[source].split()] or defaults.split()
        for row in rows:
            cells = [row.get("fundName"), row.get("roundName")]
            cells.extend(f"{LABELS[f]}: {format_value(row.get(f))}" for f in fields)
            lines.append(" · ".join(filter(None, cells)))
    return "\n".join(lines)

