import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bson import ObjectId
from google.genai import errors
from pymongo import AsyncMongoClient, MongoClient

from bot.class_queries import Plan, classify
from bot.class_service import ClassService
from bot.history import ChatHistory
from bot.messages import handle_message


class ClassWorkflow(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        binary = os.getenv("MONGOD_TEST_BIN") or shutil.which("mongod")
        if not binary:
            raise unittest.SkipTest("Set MONGOD_TEST_BIN to run MongoDB replica-set tests")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        process = subprocess.Popen([
            binary, "--bind_ip", "127.0.0.1", "--port", str(port),
            "--dbpath", folder.name, "--logpath", str(Path(folder.name) / "mongo.log"),
            "--replSet", "zfox_test", "--oplogSize", "64",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        def stop():
            process.terminate()
            process.wait(timeout=20)
        cls.addClassCleanup(stop)
        host = f"127.0.0.1:{port}"
        with MongoClient(host, directConnection=True, serverSelectionTimeoutMS=15000) as bootstrap:
            bootstrap.admin.command("replSetInitiate", {"_id": "zfox_test", "members": [{"_id": 0, "host": host}]})
        cls.uri = f"mongodb://{host}/?replicaSet=zfox_test"

    async def asyncSetUp(self):
        self.client = AsyncMongoClient(self.uri, tz_aware=True)
        self.addAsyncCleanup(self.client.close)
        self.db = self.client["test_" + str(ObjectId())]
        self.gemini = AsyncMock()
        self.svc = ClassService(self.db, {"admin"}, self.gemini, "test")
        self.planner = AsyncMock()
        self.enterContext(patch("bot.class_service.classify", self.planner))
        self.history = ChatHistory(self.enterContext(closing(sqlite3.connect(":memory:"))), 10)
        self.bot = AsyncMock()
        self.a, self.b = ObjectId(), ObjectId()
        await self.db.classrooms.insert_many([{"_id": self.a, "name": "A"}, {"_id": self.b, "name": "B"}])
        self.f = (await self.db.funds.insert_one({"classId": self.a, "name": "F"})).inserted_id
        self.scope = {"classId": self.a, "fundId": self.f}
        self.r = (await self.db.fund_rounds.insert_one({**self.scope, "name": "R"})).inserted_id
        await self.db.fund_transactions.create_index("sourcePaymentId", unique=True, sparse=True)
        await self.db.fund_payments.insert_many([
            {**self.scope, "roundId": self.r, "studentName": code, "studentCode": code, "paid": False, "amount": 100}
            for code in ["S1", "S2"]
        ])

    async def send(self, text, user="u", chat="private", plan=None, tagged=True):
        self.bot.reset_mock()
        if plan:
            self.planner.return_value = Plan(**plan)
        group = chat != "private"
        message = SimpleNamespace(message_id=str(ObjectId()), chat=SimpleNamespace(id=chat, type="GROUP" if group else "PRIVATE"),
            text=("@Bot " if group and tagged else "") + text,
            from_user=SimpleNamespace(id=user, display_name=user, is_bot=False))
        await handle_message(self.bot, message, re.compile(r"@Bot\s+(.+)"), self.gemini, "test", None, self.history, self.svc)
        return "\n".join(c.args[1] for c in self.bot.send_message.await_args_list)

    async def grant(self, role="ghi"):
        await self.send(f"/capquyen u {self.a} {role}", "admin")

    async def preview(self, **kwargs):
        result = await self.send("thao tác quỹ", plan=kwargs)
        self.assertIn("/xacnhan ", result)
        return re.search(r"/xacnhan (\w+)", result)[1]

    async def test_access_routes(self):
        self.gemini.models.generate_content.return_value = SimpleNamespace(text="hello")
        self.assertEqual(await self.send("hi"), "hello")
        self.assertEqual(await self.send("Kể một câu chuyện vui đi"), "hello")
        self.planner.assert_not_awaited()
        self.assertEqual(await self.send("hi", chat="group", tagged=False), "")
        self.assertEqual(await self.send("hi", chat="group"), "hello")
        self.planner.assert_not_awaited()
        await self.send(f"/capquyen u {self.a} ghi", "admin", "group")
        self.assertEqual(await self.svc.classes("u"), [])
        await self.grant("xem")
        self.assertIn("A", await self.send("/lop"))
        self.assertNotIn("B ·", await self.send("/lop"))
        self.assertIn("quyền ghi", await self.send("đóng quỹ", plan={"action":"pay"}))
        self.assertIn("Không tìm", await self.send("quỹ lớp B", plan={"action":"funds","classroom":"B"}))
        await self.send(f"/capquyen u {self.b} xem", "admin")
        self.assertIn("Hãy chọn", await self.send("quỹ", chat="group", plan={"action":"funds"}))
        await self.send("/lop A", chat="group")
        self.assertIn("F", await self.send("quỹ", chat="group", plan={"action":"funds"}))
        self.assertIn("Hãy chọn", await self.send("quỹ", plan={"action":"funds"}))
        self.assertEqual(len(self.history.get("group","u")), 1)

    async def test_draft_guards(self):
        await self.grant()
        code = await self.preview(action="income", amount=200, description="Thu")
        command = "/xacnhan " + code
        for user, chat in [("other","private"), ("u","other-group")]:
            self.assertIn("Mã", await self.send(command,user,chat))
        await self.send(f"/thuhoiquyen u {self.a}", "admin")
        await self.grant()
        self.assertIn("Quyền", await self.send(command))
        code = await self.preview(action="income", amount=200, description="Thu")
        await self.db.zalo_drafts.update_one({"_id":code},{"$set":{"expires":datetime(2000,1,1,tzinfo=timezone.utc)}})
        self.assertIn("Mã",await self.send("/xacnhan "+code))
        code = await self.preview(action="income", amount=200, description="Thu")
        self.assertIn("hủy",await self.send("/huy "+code))
        self.assertIn("Mã",await self.send("/xacnhan "+code))
        self.assertEqual(await self.db.fund_transactions.count_documents({}),0)

    async def test_explicit_class_id_overrides_missing_or_wrong_gemini_reference(self):
        await self.grant("xem")
        await self.send(f"/capquyen u {self.b} xem", "admin")
        for guessed in ("", "B"):
            answer = await self.send(
                f"quỹ lớp lớp có ID là {str(self.a).upper()}",
                plan={"action": "funds", "classroom": guessed},
            )
            self.assertIn("Tên: F", answer)
        await self.send(f"/thuhoiquyen u {self.b}", "admin")
        answer = await self.send(f"quỹ lớp ID: {self.b}", plan={"action": "funds"})
        self.assertIn("Không tìm thấy lớp", answer)

    async def test_lookup_and_announcement(self):
        await self.grant()
        await self.db.students.insert_many([
            {"classId": self.a, "studentCode": "31", "fullName": "Thu", "phone": "090"},
            {"classId": self.b, "studentCode": "31", "fullName": "Other", "phone": "999"},
        ])
        answer = await self.send("Số điện thoại sinh viên mã 31", chat="group", plan={
            "action":"students", "fields":["phone"], "students":["31"],
        })
        self.assertIn("090", answer)
        self.assertNotIn("999", answer)
        await self.db.fund_payments.update_one({"studentCode":"S2"}, {"$set":{"removedAt":datetime.now(timezone.utc)}})
        code = await self.preview(action="announce")
        notice = await self.send("/xacnhan "+code)
        self.assertIn("S1", notice)
        self.assertNotIn("S2", notice)
        self.assertIn("Mã", await self.send("/xacnhan "+code))
        self.assertEqual(await self.db.fund_transactions.count_documents({}), 0)

    async def test_missing_database(self):
        self.svc.db = None
        self.assertIn("gián đoạn", await self.send("/lop"))
        self.assertIn("u", await self.send("/id"))
        self.gemini.models.generate_content.return_value = SimpleNamespace(text="OK")
        self.assertEqual(await self.send("hello",plan={"action":"chat"}), "OK")

    async def test_private_followup_uses_persisted_chat_history(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "history.sqlite3"
            with closing(sqlite3.connect(path)) as db:
                self.history = ChatHistory(db, 10)
                self.gemini.models.generate_content.return_value = SimpleNamespace(text="Mình nhớ rồi.")
                await self.send("Biệt danh mình là Mây.")

            with closing(sqlite3.connect(path)) as db:
                self.history = ChatHistory(db, 10)
                self.planner.side_effect = classify
                generate = self.gemini.models.generate_content
                generate.reset_mock()
                generate.side_effect = [
                    SimpleNamespace(text='{"action":"chat"}'),
                    SimpleNamespace(text="Biệt danh bạn là Mây."),
                ]
                question = "Trong danh sách, mình vừa nói biệt danh gì?"
                self.assertEqual(await self.send(question), "Biệt danh bạn là Mây.")
                intent, chat = [call.kwargs["contents"] for call in generate.await_args_list]
                self.assertEqual(json.loads(intent), {
                    "recent_chat": [{"user": "Biệt danh mình là Mây.", "assistant": "Mình nhớ rồi."}],
                    "current_message": question,
                })
                self.assertEqual([turn.role for turn in chat], ["user", "model", "user"])
                self.assertEqual(chat[0].parts[0].text, "Biệt danh mình là Mây.")
                self.assertEqual(await self.send("/clear"), "Đã xóa lịch sử của bạn trong cuộc trò chuyện này.")
                self.assertEqual(self.history.get("private", "u"), [])

    async def test_gemini_routes_natural_language_lookup(self):
        await self.db.classrooms.update_one({"_id": self.a}, {"$set": {"name": "CNTT K4B"}})
        await self.db.students.insert_many([
            {"classId": self.a, "fullName": "Thu", "studentCode": "SV01", "phone": "555"},
            {"classId": self.b, "fullName": "Other", "studentCode": "SV02"},
        ])
        await self.grant("xem")
        self.planner.side_effect = classify
        generate = self.gemini.models.generate_content
        generate.side_effect = [
            errors.ClientError(400, {"message": "unsupported schema"}),
            SimpleNamespace(text='{"action":"students","classroom":"CNTT K4B","fields":["fullName","studentCode"]}'),
        ]
        question = "Cho xem họ tên và mã sinh viên lớp CNTT K4B"
        result = await self.send(question)
        self.assertIn("Họ tên: Thu · Mã SV: SV01", result)
        self.assertNotIn("Other", result)
        self.assertNotIn("555", result)
        first, retry = [call.kwargs for call in generate.await_args_list]
        self.assertEqual(first["contents"], question)
        self.assertIsNotNone(first["config"].response_json_schema)
        self.assertIsNone(retry["config"].response_json_schema)
        self.assertEqual(retry["config"].response_mime_type, "application/json")

    async def test_gemini_disambiguates_class_and_fund(self):
        await self.db.classrooms.update_one({"_id": self.a}, {"$set": {"name": "test"}})
        await self.db.funds.update_one({"_id": self.f}, {"$set": {"name": "Quỹ lớp"}})
        other = (await self.db.funds.insert_one({"classId": self.a, "name": "Quỹ đoàn"})).inserted_id
        await self.db.fund_transactions.insert_many([
            {**self.scope, "type": "INCOME", "amount": 100, "description": "Giao dịch đúng"},
            {"classId": self.a, "fundId": other, "type": "INCOME", "amount": 300, "description": "Quỹ khác"},
        ])
        await self.grant("xem")
        await self.send(f"/capquyen u {self.b} xem", "admin")
        self.planner.side_effect = classify
        generate = self.gemini.models.generate_content
        # Even if the model omits the class field, the explicitly named class matches.
        generate.return_value = SimpleNamespace(text='{"action":"fund_transactions","fund":"Quỹ lớp"}')
        question = "giao dịch quỹ quỹ lớp lớp test"
        result = await self.send(question)
        self.assertIn("Giao dịch đúng", result)
        self.assertNotIn("Quỹ khác", result)
        call = generate.await_args.kwargs
        self.assertEqual(call["contents"], question)
        self.assertIn('["B", "test"]', call["config"].system_instruction)

    async def test_rollback_and_dashboard(self):
        await self.grant()
        code = await self.preview(action="pay", students=["S1","S2"])
        await self.db.fund_payments.update_one({"studentCode":"S2"},{"$set":{"amount":150}})
        self.assertIn("thay đổi", await self.send("/xacnhan "+code))
        self.assertEqual(await self.db.fund_payments.count_documents({"paid":True}),0)
        self.assertEqual(await self.db.fund_transactions.count_documents({}),0)
        code = await self.preview(action="pay", students=["S1","S2"])
        self.assertIn("Đã ghi", await self.send("/xacnhan "+code))
        self.assertIn("Mã", await self.send("/xacnhan "+code))
        code = await self.preview(action="expense", amount=50, description="Mua hoa")
        await self.send("/xacnhan "+code)
        totals = await (await self.db.fund_transactions.aggregate([
            {"$match":{"fundId":self.f,"deletedAt":{"$exists":False}}},
            {"$group":{"_id":"$type","total":{"$sum":"$amount"}}}
        ])).to_list(None)
        self.assertEqual({r["_id"]:r["total"] for r in totals},{"INCOME":250,"EXPENSE":50})
        self.assertEqual(await self.db.fund_payments.count_documents({"paid":True}),2)
        self.assertEqual(await self.db.fund_transactions.count_documents({"sourcePaymentId":{"$exists":True},"externalActorId":"u"}),2)
        self.assertIn("Số dư 200",await self.send("số dư",plan={"action":"balance"}))

