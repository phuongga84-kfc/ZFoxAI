import hashlib
import re
import secrets
import unicodedata
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from google.genai import errors
from pydantic import ValidationError
from pymongo.errors import PyMongoError

from bot.class_queries import VN, RequestError, choose, classify, lookup, norm, records

WRITES = {"income", "expense", "pay", "announce"}
COMMANDS = {"/lop", "/capquyen", "/thuhoiquyen", "/quyen", "/xacnhan", "/huy"}

# Ordinary chat goes straight to the conversational model. Only candidate
# class requests need structured intent extraction; dispatch still checks grants.
CLASS_TOPIC = re.compile(
    r"\b(lop|quy|sinh vien|hoc sinh|danh sach|si so|thu quy|thu chi|khoan thu|khoan chi|"
    r"giao dich|so du|chua (dong|nop)|da (dong|nop)|dong tien|dot dong|hoc phi|"
    r"ma sv|mssv|ho so|ngay sinh|dia chi|so dien thoai|email|thu tien|chi tien|"
    r"class|students?|funds?|payments?|balance)\b|"
    r"\b(mua|thu|chi|tra|nop|dong)\b.*\d"
)


CLASS_ID = re.compile(
    r"\blop\s+(?:co\s+)?(?:id\s*(?:la\s+|[:=]\s*)?)?([0-9a-f]{24})\b"
)


def fold_text(prompt):
    folded = unicodedata.normalize("NFKD", prompt.casefold().replace("đ", "d"))
    return "".join(ch for ch in folded if not unicodedata.combining(ch))


def grant_key(user, class_id):
    return {"user": user, "class": class_id}


def class_list(rows):
    return "\n".join(f"{row['name']} · {row['_id']} · {row['role']}" for row in rows) or "Chưa được cấp quyền lớp nào."


class ClassService:
    def __init__(self, db, admins, gemini, model):
        self.db = db
        self.admins = admins
        self.gemini = gemini
        self.model = model

    async def classes(self, user):
        grants = await self.db.zalo_grants.find({"_id.user": user}).to_list(None)
        roles = {g["_id"]["class"]: g["role"] for g in grants}
        rows = await self.db.classrooms.find({"_id": {"$in": list(roles)}}, {"name": 1}).sort("name", 1).to_list(None)
        for row in rows:
            row["role"] = roles[row["_id"]]
        return rows

    async def admin_command(self, message, words):
        if message.chat.type != "PRIVATE" or message.from_user.id not in self.admins:
            raise RequestError("Lệnh này dành cho quản trị viên trong chat riêng.")
        cmd = words[0].lower()
        if cmd == "/quyen" and len(words) == 2:
            return class_list(await self.classes(words[1]))
        if cmd == "/capquyen" and len(words) == 4 and words[3] in ("xem", "ghi"):
            role = words[3]
        elif cmd == "/thuhoiquyen" and len(words) == 3:
            role = None
        else:
            raise RequestError("Dùng /capquyen <ID Zalo> <ID lớp> <xem|ghi>, /thuhoiquyen <ID Zalo> <ID lớp> hoặc /quyen <ID Zalo>.")
        if not ObjectId.is_valid(words[2]):
            raise RequestError("ID lớp không hợp lệ.")
        cid = ObjectId(words[2])
        key = {"_id": grant_key(words[1], cid)}
        if role is None:
            await self.db.zalo_grants.delete_one(key)
            return "Đã thu hồi quyền."
        if not await self.db.classrooms.find_one({"_id": cid}, {"_id": 1}):
            raise RequestError("Không tìm thấy lớp.")
        await self.db.zalo_grants.update_one(key, {"$set": {"role": role, "version": secrets.token_hex(12)}}, upsert=True)
        return "Đã cấp quyền " + role + "."

    async def dispatch(self, message, prompt, *, recent_turns=()):
        words = prompt.split()
        cmd = words[0].lower()
        user, chat = message.from_user.id, message.chat.id
        if cmd == "/id":
            return f"ID Zalo của bạn: {user}"
        try:
            plan = None
            rows = None
            if cmd not in COMMANDS:
                if not CLASS_TOPIC.search(fold_text(prompt)):
                    return None
                try:
                    if self.db is not None:
                        try:
                            rows = await self.classes(user)
                        except PyMongoError:
                            # Gemini can still recognize ordinary chat if MongoDB is down.
                            pass
                    names = [row["name"] for row in rows or ()]
                    plan = await classify(
                        self.gemini, self.model, prompt,
                        classroom_names=names, recent_turns=recent_turns,
                    )
                except (errors.APIError, ValidationError, OSError) as error:
                    status = getattr(error, "code", None)
                    suffix = f" (HTTP {status})" if isinstance(status, int) else ""
                    raise RequestError(
                        f"Gemini chưa nhận diện được yêu cầu{suffix}. Bạn thử lại nhé."
                    ) from None
                if plan.action == "chat":
                    return None
            if self.db is None:
                raise RequestError("Tính năng lớp tạm thời gián đoạn.")
            if cmd in ("/capquyen", "/thuhoiquyen", "/quyen"):
                return await self.admin_command(message, words)
            if cmd in ("/xacnhan", "/huy"):
                if len(words) != 2:
                    raise RequestError(f"Dùng {cmd} <mã>.")
                return await self.finish(message, words[1], cmd == "/huy")
            if rows is None:
                rows = await self.classes(user)
            if (cmd == "/lop" and len(words) == 1) or (plan and plan.action == "classes"):
                return class_list(rows)
            if not rows:
                raise RequestError("Bạn chưa được cấp quyền lớp.")
            selection = {"_id": {"user": user, "chat": chat}}
            if cmd == "/lop":
                reference = " ".join(words[1:])
            else:
                explicit_ids = set(CLASS_ID.findall(fold_text(prompt)))
                if len(explicit_ids) > 1:
                    raise RequestError("Hãy ghi một ID lớp cho mỗi yêu cầu.")
                reference = next(iter(explicit_ids), plan.classroom.strip())
                if not reference:
                    # Accept an exact explicit class name even if Gemini omitted it.
                    words_in_prompt = " ".join(re.findall(r"[a-z0-9]+", fold_text(prompt)))
                    candidates = [
                        row for row in rows
                        if (name := " ".join(re.findall(r"[a-z0-9]+", fold_text(row["name"]))))
                        and re.search(rf"\blop {re.escape(name)}$", words_in_prompt)
                    ]
                    if len(candidates) == 1:
                        reference = str(candidates[0]["_id"])
            if ObjectId.is_valid(reference):
                reference = reference.lower()
            if not reference and len(rows) > 1:
                current = await self.db.zalo_selections.find_one(selection)
                if current and any(row["_id"] == current["class"] for row in rows):
                    reference = str(current["class"])
            classroom = choose(rows, reference, "lớp")
            cid = classroom["_id"]
            if cmd == "/lop":
                await self.db.zalo_selections.update_one(selection, {"$set": {"class": cid}}, upsert=True)
                return "Đã chọn lớp " + classroom["name"] + "."
            grant = await self.db.zalo_grants.find_one({"_id": grant_key(user, cid)})
            if not grant:
                raise RequestError("Bạn chưa có quyền lớp này.")
            if plan.action == "maintenance":
                return "Hãy mở mục Quỹ lớp trên FoxLabs để quản lý quỹ, đợt và chỉnh sửa giao dịch."
            if plan.action in WRITES:
                if grant["role"] != "ghi":
                    raise RequestError("Thao tác này cần quyền ghi.")
                response = await self.prepare(message, classroom, plan, grant)
            else:
                response = await lookup(self.db, classroom, plan)
            if not await self.db.zalo_grants.find_one({"_id": grant["_id"], "version": grant["version"]}):
                raise RequestError("Quyền lớp đã thay đổi.")
            return response
        except RequestError as error:
            return str(error)
        except PyMongoError:
            return "Tính năng lớp tạm thời gián đoạn. Hãy thử lại sau."

    async def prepare(self, message, classroom, plan, grant):
        db = self.db
        cid = classroom["_id"]
        now = datetime.now(timezone.utc)
        draft = {"class": cid, "action": plan.action, "version": grant["version"],
                 "user": message.from_user.id, "chat": message.chat.id, "expires": now + timedelta(minutes=5)}
        if plan.date:
            try:
                date = datetime.strptime(plan.date, "%Y-%m-%d").replace(tzinfo=VN)
            except ValueError:
                raise RequestError("Hãy ghi ngày theo dạng YYYY-MM-DD.")
        else:
            date = now
        if plan.action == "announce":
            unpaid = plan.model_copy(update={"paid": False})
            rows = await records(db, cid, unpaid, "fund_payments")
            if not rows:
                raise RequestError("Không tìm thấy khoản chưa đóng.")
            notice = [f"Nhắc đóng quỹ lớp {classroom['name']}" + (f" trước ngày {plan.date}" if plan.date else "")]
            notice.extend(f"{r['studentName']} · {r['fundName']} · {r['roundName']} · {r['amount']:,} đ" for r in rows)
            draft["notice"] = "\n".join(notice)
            summary = draft["notice"]
        else:
            funds = await db.funds.find({"classId": cid}, {"name": 1}).to_list(None)
            fund = choose(funds, plan.fund, "quỹ")
            draft["fund"] = fund["_id"]
            if plan.action == "pay":
                if not plan.students:
                    raise RequestError("Hãy ghi rõ mã hoặc họ tên sinh viên cần đánh dấu đã đóng.")
                scope = {"classId": cid, "fundId": fund["_id"]}
                rounds = await db.fund_rounds.find(scope).to_list(None)
                if not plan.round_name and len(rounds) > 1:
                    open_ids = await db.fund_payments.distinct("roundId", {**scope, "paid": False, "removedAt": {"$exists": False}})
                    rounds = [r for r in rounds if r["_id"] in open_ids]
                selected = choose(rounds, plan.round_name, "đợt")
                draft["round"] = selected["_id"]
                payments = await db.fund_payments.find({**scope, "roundId": selected["_id"], "removedAt": {"$exists": False}}).to_list(None)
                targets = {}
                for ref in plan.students:
                    matches = [p for p in payments if norm(ref) in (norm(p["studentCode"]), norm(p["studentName"]))]
                    if len(matches) != 1:
                        raise RequestError(f"Hãy ghi mã sinh viên duy nhất cho {ref}.")
                    p = matches[0]
                    if not p["paid"]:
                        targets[p["_id"]] = p
                if not targets:
                    raise RequestError("Các sinh viên đã đóng khoản này.")
                draft["payments"] = [{"id": p["_id"], "amount": p["amount"]} for p in targets.values()]
                summary = f"{fund['name']} · {selected['name']}\n" + "\n".join(
                    f"{p['studentCode']} · {p['studentName']} · {p['amount']:,} đ" for p in targets.values())
            else:
                if not 0 < plan.amount <= 10**12 or not 0 < len(plan.description.strip()) <= 250:
                    raise RequestError("Hãy gửi lại loại thu/chi, số tiền dương và nội dung tối đa 250 ký tự.")
                draft.update(amount=plan.amount, description=plan.description.strip(), occurredAt=date)
                kind = "Thu" if plan.action == "income" else "Chi"
                summary = f"{kind} · {fund['name']} · {plan.amount:,} đ · {plan.description} · {date.astimezone(VN):%d/%m/%Y}"
        identity = f"{draft['chat']}:{draft['user']}:{message.message_id}"
        code = hashlib.sha256(identity.encode()).hexdigest()[:16]
        draft["preview"] = f"Lớp {classroom['name']} · {summary}\n/xacnhan {code} hoặc /huy {code} trong 5 phút."
        await db.zalo_drafts.update_one({"_id": code}, {"$setOnInsert": draft}, upsert=True)
        stored = await db.zalo_drafts.find_one({"_id": code})
        return stored["preview"]

    async def finish(self, message, code, cancel):
        db = self.db
        owner = {"_id": code, "user": message.from_user.id, "chat": message.chat.id}
        active = {**owner, "done": {"$exists": False}, "expires": {"$gt": datetime.now(timezone.utc)}}
        if cancel:
            result = await db.zalo_drafts.update_one(active, {"$set": {"done": "cancelled"}})
            return "Đã hủy." if result.modified_count else "Mã không hợp lệ, đã dùng hoặc hết hạn."

        async def commit(session):
            active["expires"] = {"$gt": datetime.now(timezone.utc)}
            draft = await db.zalo_drafts.find_one(active, session=session)
            if not draft:
                raise RequestError("Mã không hợp lệ, đã dùng hoặc hết hạn.")
            cid = draft["class"]
            guard = await db.zalo_grants.update_one(
                {"_id": grant_key(owner["user"], cid), "role": "ghi", "version": draft["version"]},
                {"$inc": {"confirmed": 1}}, session=session)
            if not guard.matched_count:
                raise RequestError("Quyền ghi đã thay đổi.")
            if not await db.classrooms.find_one({"_id": cid}, {"_id": 1}, session=session):
                raise RequestError("Lớp đã bị xóa.")
            if draft["action"] == "announce":
                result = draft["notice"]
            else:
                await self.write_fund(draft, message.from_user, session)
                result = "Đã ghi nhận thao tác quỹ."
            await db.zalo_drafts.update_one(owner, {"$set": {"done": "confirmed"}}, session=session)
            return result

        async with db.client.start_session() as session:
            return await session.with_transaction(commit)

    async def write_fund(self, draft, sender, session):
        db = self.db
        scope = {"classId": draft["class"], "fundId": draft["fund"]}
        if not await db.funds.find_one({"_id": draft["fund"], "classId": draft["class"]}, session=session):
            raise RequestError("Quỹ đã thay đổi. Hãy gửi lại yêu cầu.")
        now = datetime.now(timezone.utc)
        name = (sender.display_name or sender.id)[:160]
        row = {**scope, "actorSource": "FOXAI", "externalActorId": sender.id, "actorPlatform": "ZALO",
               "actorName": name, "approverName": name, "createdAt": now, "updatedAt": now}
        if draft["action"] != "pay":
            await db.fund_transactions.insert_one({
                **row, "type": "INCOME" if draft["action"] == "income" else "EXPENSE",
                "amount": draft["amount"], "description": draft["description"], "occurredAt": draft["occurredAt"],
            }, session=session)
            return
        selected = await db.fund_rounds.find_one({**scope, "_id": draft["round"]}, session=session)
        if not selected:
            raise RequestError("Đợt đóng đã thay đổi.")
        for item in draft["payments"]:
            payment = await db.fund_payments.find_one_and_update({
                **scope, "_id": item["id"], "roundId": draft["round"], "paid": False, "amount": item["amount"],
                "removedAt": {"$exists": False},
            }, {"$set": {"paid": True, "paidAt": now, "updatedAt": now}}, session=session)
            if not payment:
                raise RequestError("Trạng thái hoặc số tiền đã thay đổi. Hãy kiểm tra và gửi lại yêu cầu.")
            await db.fund_transactions.insert_one({
                **row, "type": "INCOME", "amount": item["amount"], "occurredAt": now,
                "description": f"{payment['studentName']} · {selected['name']}"[:250], "sourcePaymentId": item["id"],
            }, session=session)

