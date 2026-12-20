"""The assistant end to end, with the model and Telegram replaced by fakes."""

import asyncio
import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import stk.extensions as ext
from sqlalchemy import select
from stk.tasks import run_next
from stk.tasks.models import Job
from stk.testing import migrated_app, signed_in_client
from stk.user.models import User

from nosy.app import extensions
from nosy.assistant import agenda, agent, brief, reminders, telegram
from nosy.assistant.models import Commitment, Exchange, Profile
from nosy.assistant.tools import tools_for
from nosy.memory.models import Memory
from nosy.settings import Config

SECRET = "s3cret-for-tests"
HOOK = {"X-Telegram-Bot-Api-Secret-Token": SECRET}


class FakeStream:
    def __init__(self, text):
        self.text = text

    async def __aiter__(self):
        yield SimpleNamespace(type="text", snapshot=self.text)

    async def get_final_message(self):
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=self.text)],
            stop_reason="end_turn",
            usage=SimpleNamespace(
                input_tokens=11,
                cache_read_input_tokens=7,
                cache_creation_input_tokens=3,
                output_tokens=5,
                server_tool_use=SimpleNamespace(web_search_requests=2),
            ),
        )


class FakeClient:
    """Records what `reply` sends to the model and answers with fixed text."""

    def __init__(self, text="Noted."):
        self.text = text
        self.sent = None
        self.beta = SimpleNamespace(messages=SimpleNamespace(tool_runner=self.run))

    def run(self, **params):
        self.sent = params

        async def turns():
            yield FakeStream(self.text)

        return turns()


class Case(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = self.enterContext(
            migrated_app(
                "nosy.app",
                Config,
                extensions,
                TELEGRAM_WEBHOOK_SECRET=SECRET,
                TELEGRAM_BOT_TOKEN="test-token",
            )
        )

    async def asyncSetUp(self):
        async with ext.async_session_factory() as session:
            users = [
                User(
                    email=f"{name}@example.com",
                    password="x",
                    active=True,
                    confirmed_at=datetime.now(),
                )
                for name in ("ann", "bob")
            ]
            session.add_all(users)
            await session.flush()
            self.ann, self.bob = (u.id for u in users)
            session.add(
                Profile(user_id=self.ann, timezone="Europe/Berlin", telegram_chat_id=42)
            )
            session.add(Memory(user_id=self.bob, content="Bob's secret."))
            await session.commit()

    async def _rows(self, model, **where):
        async with ext.async_session_factory() as session:
            return (await session.scalars(select(model).filter_by(**where))).all()


class ReplyTests(Case):
    async def test_reply_sends_memories_and_history_and_stores_the_exchange(self):
        async with ext.async_session_factory() as session:
            session.add(Memory(user_id=self.ann, content="Likes tea.", verified=True))
            session.add(Memory(user_id=self.ann, content="Maybe vegan."))
            session.add(Exchange(user_id=self.ann, user_text="hi", reply="hello"))
            await session.commit()
        fake = FakeClient("Tea it is.")
        seen = []

        async def on_text(so_far):
            seen.append(so_far)

        with patch.object(agent, "client", return_value=fake):
            async with self.app.app_context():
                answer = await agent.reply(
                    self.ann, "what do I drink?", on_text=on_text
                )

        self.assertEqual(answer, "Tea it is.")
        self.assertEqual(seen, ["Tea it is."])
        memories = fake.sent["system"][1]["text"]
        self.assertIn("Likes tea.", memories)
        self.assertIn("Maybe vegan. (unconfirmed)", memories)
        self.assertNotIn("Bob's secret.", memories)  # another user's memory
        roles = [m["role"] for m in fake.sent["messages"]]
        self.assertEqual(roles, ["user", "assistant", "user"])
        # The new message carries its time; the stored one stays as typed.
        self.assertRegex(
            fake.sent["messages"][-1]["content"][-1]["text"],
            r"^\[\w{3} \d{4}-\d\d-\d\d \d\d:\d\d\] what do I drink\?$",
        )
        stored = (await self._rows(Exchange, user_id=self.ann))[-1]
        self.assertEqual((stored.user_text, stored.reply), ("what do I drink?", answer))
        self.assertEqual(
            (stored.input_tokens, stored.cached_tokens, stored.output_tokens),
            (11, 7, 5),
        )


class ToolTests(Case):
    async def test_tools_reach_only_their_own_users_memories(self):
        remember, update_memory, forget = tools_for(self.ann)[:3]
        async with self.app.app_context():
            await remember.call({"content": "Has a dog."})
            (mine,) = await self._rows(Memory, user_id=self.ann)
            self.assertFalse(mine.verified)
            (bobs,) = await self._rows(Memory, user_id=self.bob)

            for tool, args in (
                (update_memory, {"memory_id": bobs.id, "content": "hacked"}),
                (forget, {"memory_id": bobs.id}),
            ):
                self.assertIn("No memory", await tool.call(args))
            (still,) = await self._rows(Memory, user_id=self.bob)
            self.assertEqual(still.content, "Bob's secret.")

            await forget.call({"memory_id": mine.id})
            self.assertEqual(await self._rows(Memory, user_id=self.ann), [])


class ReminderTests(Case):
    async def test_a_reminder_is_queued_listed_and_cancelled_by_its_owner_only(self):
        remind, listing, cancel = tools_for(self.ann)[3:6]
        async with self.app.app_context():
            self.assertIn(
                "already past",
                await remind.call({"message": "x", "when": "2020-01-01T09:00"}),
            )
            set_ = await remind.call(
                {"message": "Call mum", "when": "2099-03-02T09:00", "repeat": "weekly"}
            )
            self.assertIn("2099-03-02 09:00, repeats weekly: Call mum", set_)
            (row,) = await self._rows(Job, name="send_reminder")
            # 09:00 in Berlin, stored as the server's own local time.
            due = datetime(2099, 3, 2, 9, tzinfo=ZoneInfo("Europe/Berlin"))
            self.assertEqual(row.run_after, due.astimezone().replace(tzinfo=None))

            bobs = tools_for(self.bob)[3:6]
            self.assertEqual(await bobs[1].call({}), "None pending.")
            self.assertIn("No pending", await bobs[2].call({"reminder_id": row.id}))
            self.assertIn("Call mum", await listing.call({}))
            self.assertIn("cancelled", await cancel.call({"reminder_id": row.id}))
            self.assertEqual(await self._rows(Job, name="send_reminder"), [])

    async def test_a_due_routine_is_sent_and_queues_its_next_run(self):
        zone = ZoneInfo("Europe/Berlin")
        last_week = datetime.now(zone) - timedelta(days=8)
        async with ext.async_session_factory() as session:
            reminders.schedule(session, self.ann, "Stretch", last_week, "daily")
            await session.commit()
        with patch.object(telegram, "send", AsyncMock()) as send:
            async with self.app.app_context():
                # The reminder job, then the delivery job it queued.
                self.assertTrue(await run_next())
                self.assertTrue(await run_next())
        send.assert_awaited_once_with(42, "Reminder: Stretch")
        (nxt,) = await self._rows(Job, name="send_reminder", status="queued")
        at = datetime.fromisoformat(nxt.payload["at"])
        # The eight missed days are skipped, and the hour is kept.
        self.assertGreater(at, datetime.now(zone))
        self.assertLess(at, datetime.now(zone) + timedelta(days=1, minutes=1))
        self.assertEqual((at.hour, at.minute), (last_week.hour, last_week.minute))

    def test_weekday_routines_skip_the_weekend(self):
        friday = datetime(2026, 12, 18, 8, tzinfo=ZoneInfo("UTC"))
        self.assertEqual(
            reminders.next_run(friday, "weekdays", friday).strftime("%a %d"), "Mon 21"
        )


class CommitmentTests(Case):
    async def _tap(self, chat_id, data):
        update = {
            "callback_query": {
                "id": "q1",
                "data": data,
                "message": {
                    "message_id": 7,
                    "chat": {"id": chat_id, "type": "private"},
                },
            }
        }
        with patch.object(telegram, "call", AsyncMock()) as call:
            response = await self.app.test_client().post(
                "/telegram/webhook", json=update, headers=HOOK
            )
        self.assertEqual(response.status_code, 200)
        return [c.args[0] for c in call.await_args_list]

    async def test_a_due_commitment_is_checked_and_closed_by_its_own_chat(self):
        commit, close = tools_for(self.ann)[6:8]
        async with self.app.app_context():
            self.assertIn(
                "already past",
                await commit.call({"text": "x", "due": "2020-01-01T09:00"}),
            )
            await commit.call({"text": "Send the invoice", "due": "2099-01-01T09:00"})
        (row,) = await self._rows(Commitment, user_id=self.ann)
        (check,) = await self._rows(Job, name="check_commitment")

        # It is in the next reply's context, with its due time in Berlin.
        fake = FakeClient()
        with patch.object(agent, "client", return_value=fake):
            async with self.app.app_context():
                await agent.reply(self.ann, "hi")
        self.assertIn(
            f"[{row.id}] Send the invoice (due Thu 2099-01-01 09:00)",
            fake.sent["system"][1]["text"],
        )

        # Make it due now and run the check: a message with three buttons.
        async with ext.async_session_factory() as session:
            (await session.get(Commitment, row.id)).due_at = datetime(2020, 1, 1)
            (await session.get(Job, check.id)).run_after = datetime(2020, 1, 1)
            await session.commit()
        with patch.object(telegram, "call", AsyncMock()) as call:
            async with self.app.app_context():
                self.assertTrue(await run_next())
        buttons = call.await_args.kwargs["reply_markup"]["inline_keyboard"][0]
        self.assertEqual(
            [b["callback_data"] for b in buttons],
            [f"c:{row.id}:{k}" for k in ("done", "later", "dropped")],
        )

        # A tap from another chat, or with a made-up choice, changes nothing.
        for chat, data in ((999, f"c:{row.id}:done"), (42, f"c:{row.id}:nope")):
            self.assertEqual(await self._tap(chat, data), ["answerCallbackQuery"])
        (same,) = await self._rows(Commitment, id=row.id)
        self.assertEqual(same.status, "open")

        # "Tomorrow" keeps it open and queues a new check; "Done" closes it.
        await self._tap(42, f"c:{row.id}:later")
        self.assertEqual(
            len(await self._rows(Job, name="check_commitment", status="queued")), 1
        )
        calls = await self._tap(42, f"c:{row.id}:done")
        self.assertEqual(calls, ["answerCallbackQuery", "editMessageText"])
        (closed,) = await self._rows(Commitment, id=row.id)
        self.assertEqual(closed.status, "done")
        self.assertIsNotNone(closed.closed_at)

        # The page lists only the owner's, and only the owner can close one.
        async with ext.async_session_factory() as session:
            session.add(Commitment(user_id=self.ann, text="Call the bank"))
            await session.commit()
        ann = await signed_in_client(self.app, "ann@example.com")
        bob = await signed_in_client(self.app, "bob@example.com")
        listed = (await (await ann.get("/api/commitments")).get_json())["items"]
        self.assertEqual([i["status"] for i in listed], ["open", "done"])
        self.assertEqual(
            (await (await bob.get("/api/commitments")).get_json())["items"], []
        )
        mine = listed[0]["id"]
        theirs = await bob.post(f"/api/commitment/{mine}", json={"status": "done"})
        self.assertEqual(theirs.status_code, 404)
        closed = await ann.post(f"/api/commitment/{mine}", json={"status": "dropped"})
        self.assertEqual(closed.status_code, 200)

        # Once closed it cannot be closed again.
        async with self.app.app_context():
            self.assertIn(
                "No open",
                await close.call({"commitment_id": row.id, "outcome": "dropped"}),
            )


ICS = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:test
BEGIN:VEVENT
UID:1
DTSTART;TZID=Europe/Berlin:20261201T090000
DTEND;TZID=Europe/Berlin:20261201T093000
RRULE:FREQ=DAILY
SUMMARY:Standup
END:VEVENT
BEGIN:VEVENT
UID:2
DTSTART:20261221T160000Z
DTEND:20261221T170000Z
SUMMARY:Dentist
LOCATION:Mitte
END:VEVENT
BEGIN:VEVENT
UID:3
DTSTART;VALUE=DATE:20261221
DTEND;VALUE=DATE:20261222
SUMMARY:Holiday
END:VEVENT
END:VCALENDAR"""


class BriefTests(Case):
    def test_a_day_is_read_in_the_users_zone_with_repeats_expanded(self):
        berlin = ZoneInfo("Europe/Berlin")
        self.assertEqual(
            agenda.events(ICS, date(2026, 12, 21), berlin),
            ["All day: Holiday", "09:00-09:30 Standup", "17:00-18:00 Dentist (Mitte)"],
        )
        self.assertEqual(
            agenda.events(ICS, date(2026, 12, 22), berlin), ["09:00-09:30 Standup"]
        )

    async def test_saving_settings_keeps_one_brief_queued_and_it_repeats(self):
        ann = await signed_in_client(self.app, "ann@example.com")
        for bad in (
            {"timezone": "Mars/Base"},
            {"timezone": "UTC", "brief_at": "7 o'clock"},
            {"timezone": "UTC", "calendar_url": "file:///etc/passwd"},
        ):
            refused = await ann.post("/api/assistant", json={"item": bad})
            self.assertEqual(refused.status_code, 400)
        good = {
            "timezone": "Europe/Berlin",
            "brief_at": "07:30",
            "calendar_url": "webcal://cal.example.com/ann.ics",
        }
        for _ in range(2):
            saved = await ann.post("/api/assistant", json={"item": good})
            self.assertEqual(saved.status_code, 200)
        (queued,) = await self._rows(Job, name="morning_brief")
        at = datetime.fromisoformat(queued.payload["at"])
        berlin = ZoneInfo("Europe/Berlin")
        self.assertEqual(at.astimezone(berlin).strftime("%H:%M"), "07:30")
        self.assertGreater(at, datetime.now(berlin))

        # Run it now: calendar, the open commitment, and tomorrow's run queued.
        async with ext.async_session_factory() as session:
            (await session.get(Job, queued.id)).run_after = datetime(2020, 1, 1)
            session.add(Commitment(user_id=self.ann, text="Send the invoice"))
            await session.commit()
        fetched = AsyncMock(return_value=["09:00-09:30 Standup"])
        with (
            patch.object(agenda, "day_of", fetched),
            patch.object(telegram, "call", AsyncMock()) as call,
        ):
            async with self.app.app_context():
                # The brief job, then the delivery job it queued.
                self.assertTrue(await run_next())
                self.assertTrue(await run_next())
        self.assertEqual(fetched.await_args.args[0], good["calendar_url"])
        sent = call.await_args.kwargs["text"]
        for part in ("Good morning", "09:00-09:30 Standup", "Send the invoice"):
            self.assertIn(part, sent)
        (again,) = await self._rows(Job, name="morning_brief", status="queued")
        self.assertGreater(
            datetime.fromisoformat(again.payload["at"]), datetime.now(berlin)
        )

        # Clearing the time empties the queue.
        await ann.post("/api/assistant", json={"item": {**good, "brief_at": ""}})
        self.assertEqual(
            await self._rows(Job, name="morning_brief", status="queued"), []
        )

    async def test_a_broken_calendar_does_not_cost_the_rest_of_the_brief(self):
        async with ext.async_session_factory() as session:
            profile = await session.get(Profile, self.ann)
            profile.calendar_url = "https://cal.example.com/x.ics"
            session.add(Commitment(user_id=self.ann, text="Call the bank"))
            await session.flush()
            with patch.object(agenda, "day_of", AsyncMock(side_effect=OSError("down"))):
                text = await brief.compose(
                    session, profile, datetime.now(ZoneInfo("Europe/Berlin"))
                )
        self.assertIn("could not be read", text)
        self.assertIn("Call the bank", text)


class EventTests(Case):
    async def test_an_automation_posts_as_its_tokens_user_only(self):
        ann = await signed_in_client(self.app, "ann@example.com")
        token = (await (await ann.post("/api/assistant/token", json={})).get_json())[
            "token"
        ]
        post = self.app.test_client().post
        auth = {"Authorization": f"Bearer {token}"}

        for headers, body, status in (
            ({}, {"type": "notify", "text": "x"}, 401),
            (
                {"Authorization": "Bearer nosy_wrong"},
                {"type": "notify", "text": "x"},
                401,
            ),
            (auth, {"type": "delete_everything", "text": "x"}, 400),
            (auth, {"type": "notify", "text": ""}, 400),
            (auth, {"type": "notify", "text": "x" * 8001}, 400),
        ):
            response = await post("/events", json=body, headers=headers)
            self.assertEqual(response.status_code, status)
        self.assertEqual(await self._rows(Job, name="handle_event"), [])

        for kind, text in (
            ("remember", "Parcel arrives Friday."),
            ("notify", "Build finished."),
            ("ask", "New mail from the bank."),
        ):
            response = await post(
                "/events", json={"type": kind, "text": text}, headers=auth
            )
            self.assertEqual(response.status_code, 202)
        fake = FakeClient("The bank wrote; nothing urgent.")
        with (
            patch.object(agent, "client", return_value=fake),
            patch.object(telegram, "call", AsyncMock()) as call,
        ):
            async with self.app.app_context():
                while await run_next():
                    pass
        (kept,) = await self._rows(Memory, user_id=self.ann)
        self.assertEqual(
            (kept.content, kept.verified, kept.source),
            ("Parcel arrives Friday.", False, "event"),
        )
        sent = [c.kwargs["text"] for c in call.await_args_list]
        self.assertEqual(sent, ["Build finished.", "The bank wrote; nothing urgent."])
        self.assertIn("From my automation", str(fake.sent["messages"][-1]["content"]))
        self.assertTrue(all(c.kwargs["chat_id"] == 42 for c in call.await_args_list))

        # A replaced token stops working at once.
        await ann.post("/api/assistant/token", json={})
        stale = await post(
            "/events", json={"type": "notify", "text": "x"}, headers=auth
        )
        self.assertEqual(stale.status_code, 401)


class WebhookTests(Case):
    async def _post(self, chat_id, text, headers=HOOK, kind="private"):
        update = {
            "update_id": 1,
            "message": {"chat": {"id": chat_id, "type": kind}, "text": text},
        }
        with (
            patch.object(telegram, "reply", AsyncMock(return_value="ok")) as reply,
            patch.object(telegram, "call", AsyncMock()) as call,
        ):
            response = await self.app.test_client().post(
                "/telegram/webhook", json=update, headers=headers
            )
            # The answer is sent after the webhook returns; let it finish.
            pending = [
                t for t in asyncio.all_tasks() if t is not asyncio.current_task()
            ]
            await asyncio.gather(*pending)
        return response, reply, call

    async def test_a_call_without_the_secret_is_refused(self):
        for headers in ({}, {"X-Telegram-Bot-Api-Secret-Token": "wrong"}):
            response, reply, call = await self._post(42, "hi", headers)
            self.assertEqual(response.status_code, 403)
            reply.assert_not_awaited()
            call.assert_not_awaited()

    async def test_an_unlinked_chat_gets_its_id_and_no_answer(self):
        response, reply, call = await self._post(999, "hi")
        self.assertEqual(response.status_code, 200)
        reply.assert_not_awaited()
        call.assert_awaited_once()
        self.assertIn("999", call.await_args.kwargs["text"])

    async def test_a_linked_chat_is_answered_as_its_user(self):
        response, reply, call = await self._post(42, "hello")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(reply.await_args.args[:2], (self.ann, "hello"))
        self.assertEqual(call.await_args.args[0], "sendMessage")
        self.assertEqual(call.await_args.kwargs["chat_id"], 42)

    async def test_a_group_or_a_disabled_account_gets_no_answer(self):
        # A group, even one whose id was somehow linked, is never answered.
        _, reply, call = await self._post(42, "hello", kind="group")
        reply.assert_not_awaited()
        call.assert_not_awaited()

        async with ext.async_session_factory() as session:
            (await session.get(User, self.ann)).active = False
            session.add(Job(name="deliver", payload={"user_id": self.ann, "text": "x"}))
            await session.commit()
        _, reply, call = await self._post(42, "hello")
        reply.assert_not_awaited()
        with patch.object(telegram, "call", AsyncMock()) as call:
            async with self.app.app_context():
                self.assertTrue(await run_next())
        call.assert_not_awaited()

    async def test_cleared_history_no_longer_reaches_the_model(self):
        async with ext.async_session_factory() as session:
            session.add(
                Exchange(user_id=self.ann, user_text="my pin is 4321", reply="ok")
            )
            await session.commit()
        ann = await signed_in_client(self.app, "ann@example.com")
        cleared = await ann.post("/api/assistant/history/clear", json={})
        self.assertEqual(cleared.status_code, 200)
        fake = FakeClient()
        with patch.object(agent, "client", return_value=fake):
            async with self.app.app_context():
                await agent.reply(self.ann, "hi")
        self.assertNotIn("4321", str(fake.sent["messages"]))
        self.assertEqual(len(fake.sent["messages"]), 1)

    def test_a_floating_calendar_time_is_the_users_clock_time(self):
        ics = ICS.replace(b"DTSTART:20261221T160000Z", b"DTSTART:20261221T160000")
        ics = ics.replace(b"DTEND:20261221T170000Z", b"DTEND:20261221T170000")
        lines = agenda.events(ics, date(2026, 12, 21), ZoneInfo("Asia/Dubai"))
        self.assertIn("16:00-17:00 Dentist (Mitte)", lines)


class MemoryApiTests(Case):
    async def test_a_user_sees_and_changes_only_their_own_memories(self):
        (bobs,) = await self._rows(Memory, user_id=self.bob)
        ann = await signed_in_client(self.app, "ann@example.com")

        listed = await (await ann.get("/api/memories")).get_json()
        self.assertEqual(listed["total"], 0)
        for response in (
            await ann.post(f"/api/memory/{bobs.id}", json={"item": {"content": "x"}}),
            await ann.delete(f"/api/memory/{bobs.id}"),
        ):
            self.assertEqual(response.status_code, 404)

        bob = await signed_in_client(self.app, "bob@example.com")
        edited = await bob.post(
            f"/api/memory/{bobs.id}", json={"item": {"content": "Bob's fact."}}
        )
        self.assertEqual(edited.status_code, 200)
        (row,) = await self._rows(Memory, user_id=self.bob)
        self.assertEqual((row.content, row.verified), ("Bob's fact.", True))

    async def test_usage_prices_only_the_signed_in_users_exchanges(self):
        with patch.object(agent, "client", return_value=FakeClient()):
            async with self.app.app_context():
                await agent.reply(self.ann, "hi")
                await agent.reply(self.ann, "again")
                await agent.reply(self.bob, "hello")
        ann = await signed_in_client(self.app, "ann@example.com")
        usage = await (await ann.get("/api/usage")).get_json()
        (day,) = usage["days"]
        self.assertEqual(
            (day["messages"], day["input"], day["cached"], day["searches"]),
            (2, 28, 14, 4),
        )
        # Per reply: 11 in at $2, 3 written at $2.50, 7 cached at $0.10 and
        # 5 out at $10 per million, plus 2 searches at one cent.
        each = (11 * 2 + 3 * 2.5 + 7 * 0.1 + 5 * 10) / 1e6 + 0.02
        self.assertEqual(usage["cost"], round(2 * each, 4))
        self.assertEqual((await ann.get("/usage/")).status_code, 200)
        anon = await self.app.test_client().get("/api/usage")
        self.assertNotEqual(anon.status_code, 200)

    def test_long_answers_split_under_telegrams_limit(self):
        text = "\n\n".join(["word " * 300] * 6) + "\n\n" + "x" * 9000
        pieces = telegram.chunks(text)
        self.assertTrue(all(len(p) <= telegram.LIMIT for p in pieces))
        self.assertEqual("".join(pieces).replace("\n", ""), text.replace("\n", ""))
