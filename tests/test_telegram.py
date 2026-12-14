import json
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from momukbot.rank_local import nearby_reply
from momukbot.chat.telegram import (
    PendingNearbySelection,
    TelegramBot,
    TelegramJob,
    chunk_text,
    command_argument,
    mask_chat_id,
)
from momukbot.config import Settings
from momukbot.core.models import RequestLocation
from momukbot import telegram_ops


def test_chunk_text_splits_long_message() -> None:
    chunks = chunk_text("a" * 5000, 1000)

    assert len(chunks) == 5
    assert all(len(chunk) <= 1000 for chunk in chunks)


def test_mask_chat_id_keeps_only_short_suffix() -> None:
    assert mask_chat_id("7988775171") == "***5171"
    assert mask_chat_id("-100999") == "***0999"
    assert mask_chat_id("123") == "***"


def test_command_argument_returns_lowercase_suffix() -> None:
    assert command_argument("/set_chat_room confirm") == "confirm"
    assert command_argument("/set_chat_room") == ""


def test_get_updates_http_timeout_exceeds_long_poll_timeout(monkeypatch) -> None:
    observed: dict[str, int] = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self) -> bytes:
            return b'{"ok": true, "result": []}'

    def fake_urlopen(req, timeout: int):
        observed["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr(telegram_ops, "urlopen", fake_urlopen)

    payload = telegram_ops.TelegramApiClient("token").get_updates(timeout=30, limit=None)

    assert payload == {"ok": True, "result": []}
    assert observed["timeout"] > 30


def test_send_long_message_adds_part_numbers_only_when_split() -> None:
    bot = RecordingTelegramBot()

    bot.send_long_message("123", "서면 추천")
    assert bot.calls[0][1]["text"] == "서면 추천"

    bot.calls.clear()
    bot.send_long_message("123", ("서면 추천\n\n" + ("a" * 4000)))

    texts = [str(call[1]["text"]) for call in bot.calls]
    assert texts[0].startswith("(1/2)\n")
    assert texts[1].startswith("(2/2)\n")


class FakeService:
    def handle_text(self, chat_id: str, text: str) -> str:
        return "추천 결과"

    def handle_location(self, chat_id: str, latitude: float, longitude: float, text: str) -> str:
        return f"위치 추천: {text}"


class UnknownService:
    def handle_text(self, chat_id: str, text: str) -> None:
        return None


class RecordingLocationService:
    def __init__(self) -> None:
        self.location_calls: list[tuple[str, float, float, str]] = []

    def handle_text(self, chat_id: str, text: str) -> str:
        return "text"

    def handle_location(self, chat_id: str, latitude: float, longitude: float, text: str) -> str:
        self.location_calls.append((chat_id, latitude, longitude, text))
        return f"위치 추천: {text}"


class RecordingTelegramBot(TelegramBot):
    def __init__(self, settings: Settings | None = None, service=None) -> None:
        self.recording_api = RecordingTelegramApi()
        super().__init__(
            settings or make_settings(),
            service or FakeService(),  # type: ignore[arg-type]
            api=self.recording_api,
        )

    @property
    def calls(self) -> list[tuple[str, dict[str, object], str]]:
        return self.recording_api.calls


class RecordingTelegramApi:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object], str]] = []

    def get_updates(self, offset: int | None = None, timeout: int = 30):
        params: dict[str, str | int] = {"timeout": timeout}
        if offset is not None:
            params["offset"] = offset
        self.calls.append(("getUpdates", params, "GET"))
        return {"ok": True, "result": []}

    def send_message(self, chat_id: str, text: str, reply_markup: dict[str, object] | None = None) -> None:
        params: dict[str, object] = {"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"}
        if reply_markup is not None:
            params["reply_markup"] = reply_markup
        self.calls.append(
            (
                "sendMessage",
                params,
                "POST",
            )
        )

    def send_chat_action(self, chat_id: str, action: str) -> None:
        self.calls.append(("sendChatAction", {"chat_id": chat_id, "action": action}, "POST"))

    def set_my_commands(self, commands: list[dict[str, str]], scope: dict[str, str] | None = None) -> None:
        params: dict[str, object] = {"commands": commands}
        if scope is not None:
            params["scope"] = scope
        self.calls.append(("setMyCommands", params, "POST"))


def test_handle_update_enqueues_job() -> None:
    bot = RecordingTelegramBot(make_settings(allow_all_chats=True))

    bot.handle_update({"message": {"chat": {"id": 123}, "text": "서면 맛집 추천"}})

    job = bot.jobs.get_nowait()
    assert job == TelegramJob(chat_id="123", text="서면 맛집 추천")
    assert "123" in bot.busy_chats


def test_handle_update_asks_for_location_on_current_location_request() -> None:
    bot = RecordingTelegramBot(make_settings(allow_all_chats=True))

    bot.handle_update({"message": {"chat": {"id": 123, "type": "private"}, "text": "내 주변 야식 맛집 추천"}})

    assert bot.jobs.empty()
    assert bot.pending_location_text["123"] == "내 주변 야식 맛집 추천"
    assert bot.calls[0][0] == "sendMessage"
    assert "현재 위치를 보내주세요" in str(bot.calls[0][1]["text"])
    assert "첨부 메뉴에서 위치를 직접 보내주세요" in str(bot.calls[0][1]["text"])
    assert bot.calls[0][1]["reply_markup"] == {
        "keyboard": [[{"text": "현재 위치 보내기", "request_location": True}]],
        "resize_keyboard": True,
        "one_time_keyboard": True,
    }


def test_handle_update_nearby_command_asks_for_location() -> None:
    bot = RecordingTelegramBot(make_settings(allow_all_chats=True))

    bot.handle_update({"message": {"chat": {"id": 123, "type": "private"}, "text": "/nearby 야식"}})

    assert bot.jobs.empty()
    assert bot.pending_location_text["123"] == "내 주변 야식 맛집 추천"
    assert bot.calls[0][0] == "sendMessage"
    assert "현재 위치를 보내주세요" in str(bot.calls[0][1]["text"])
    assert "첨부 메뉴에서 위치를 직접 보내주세요" in str(bot.calls[0][1]["text"])
    assert bot.calls[0][1]["reply_markup"] == {
        "keyboard": [[{"text": "현재 위치 보내기", "request_location": True}]],
        "resize_keyboard": True,
        "one_time_keyboard": True,
    }


def test_handle_update_enqueues_location_job_with_pending_text() -> None:
    bot = RecordingTelegramBot(make_settings(allow_all_chats=True))
    bot.pending_location_text["123"] = "내 주변 야식 맛집 추천"

    bot.handle_update(
        {
            "message": {
                "chat": {"id": 123, "type": "private"},
                "location": {"latitude": 37.5219, "longitude": 126.8644},
            }
        }
    )

    assert bot.jobs.empty()
    assert "123" not in bot.pending_location_text
    assert bot.pending_nearby_selection["123"].location == RequestLocation(latitude=37.5219, longitude=126.8644)
    assert bot.calls[0][0] == "sendMessage"
    assert "어떤 기준으로 찾을까요" in str(bot.calls[0][1]["text"])
    assert bot.calls[0][1]["reply_markup"] == {
        "keyboard": [[{"text": "식사"}, {"text": "한잔"}]],
        "resize_keyboard": True,
        "one_time_keyboard": True,
    }


def test_nearby_selection_enqueues_location_job_after_second_choice() -> None:
    bot = RecordingTelegramBot(make_settings(allow_all_chats=True))
    bot.pending_nearby_selection["123"] = PendingNearbySelection(
        location=RequestLocation(latitude=37.5219, longitude=126.8644),
        chat_type="private",
    )

    bot.handle_update({"message": {"chat": {"id": 123, "type": "private"}, "text": "식사"}})

    assert bot.jobs.empty()
    assert bot.pending_nearby_selection["123"].first_choice == "식사"
    assert bot.calls[0][0] == "sendMessage"
    assert "식사 종류를 골라주세요" in str(bot.calls[0][1]["text"])
    assert bot.calls[0][1]["reply_markup"] == {
        "keyboard": [
            [{"text": "한식"}, {"text": "중식"}, {"text": "일식"}],
            [{"text": "양식"}, {"text": "패스트푸드"}, {"text": "아무거나"}],
        ],
        "resize_keyboard": True,
        "one_time_keyboard": True,
    }

    bot.handle_update({"message": {"chat": {"id": 123, "type": "private"}, "text": "패스트푸드"}})

    job = bot.jobs.get_nowait()
    assert job.chat_id == "123"
    assert job.text == "내 주변 패스트푸드 추천"
    assert job.chat_type == "private"
    assert job.location == RequestLocation(latitude=37.5219, longitude=126.8644)
    assert "123" not in bot.pending_nearby_selection


def test_nearby_drink_selection_maps_to_pub_request() -> None:
    bot = RecordingTelegramBot(make_settings(allow_all_chats=True))
    bot.pending_nearby_selection["123"] = PendingNearbySelection(
        location=RequestLocation(latitude=37.5219, longitude=126.8644),
        chat_type="private",
    )

    bot.handle_update({"message": {"chat": {"id": 123, "type": "private"}, "text": "한잔"}})
    bot.handle_update({"message": {"chat": {"id": 123, "type": "private"}, "text": "이자카야"}})

    job = bot.jobs.get_nowait()
    assert job.text == "내 주변 이자카야 술집 추천"
    assert job.location == RequestLocation(latitude=37.5219, longitude=126.8644)


def test_process_location_job_uses_location_service_entrypoint() -> None:
    service = RecordingLocationService()
    bot = RecordingTelegramBot(make_settings(allow_all_chats=True), service)

    bot.process_job(
        TelegramJob(
            chat_id="123",
            text="내 주변 맛집 추천",
            chat_type="private",
            location=RequestLocation(latitude=37.5219, longitude=126.8644),
        )
    )

    assert service.location_calls == [("123", 37.5219, 126.8644, "내 주변 맛집 추천")]
    assert bot.calls[1][0] == "sendMessage"
    assert "위치 추천" in str(bot.calls[1][1]["text"])


def test_default_policy_rejects_regular_message_without_allowed_chat() -> None:
    bot = RecordingTelegramBot(make_settings())

    bot.handle_update({"message": {"chat": {"id": 123}, "text": "서면 맛집 추천"}})

    assert bot.jobs.empty()
    assert bot.calls == []


def test_env_allowed_chat_enqueues_job(tmp_path: Path) -> None:
    bot = RecordingTelegramBot(make_settings(tmp_path, allowed_chat_ids=("123",)))

    bot.handle_update({"message": {"chat": {"id": 123}, "text": "서면 맛집 추천"}})

    job = bot.jobs.get_nowait()
    assert job == TelegramJob(chat_id="123", text="서면 맛집 추천")


def test_registered_momuk_room_enqueues_job_outside_env_allowlist(tmp_path: Path) -> None:
    tmp_path.joinpath("telegram_rooms.json").write_text(
        json.dumps({"momuk_chat_id": "-100999"}),
        encoding="utf-8",
    )
    bot = RecordingTelegramBot(make_settings(tmp_path, allowed_chat_ids=("123",)))

    bot.handle_update({"message": {"chat": {"id": -100999}, "text": "서면 맛집 추천"}})

    job = bot.jobs.get_nowait()
    assert job == TelegramJob(chat_id="-100999", text="서면 맛집 추천")


def test_offlineask_location_ranks_only_eligible_owned_candidates(tmp_path, monkeypatch):
    tmp_path.joinpath("telegram_rooms.json").write_text(
        json.dumps({"momuk_chat_id": "123"}), encoding="utf-8"
    )
    path = tmp_path / "synthetic-restaurants.json"
    rows = [
        ("a", "Fixture A", 37, ["한식"]),
        ("b", "Fixture B", 37.001, ["한식"]),
        ("c", "Fixture C", 37.002, ["한식"]),
        ("d", "Fixture D", 37.003, ["한식"]),
        ("soup", "Excluded soup", 37, ["한식", "국밥"]),
        ("far", "Outside radius", 37.02, ["한식"]),
    ]
    path.write_text(json.dumps({"candidates": [
        dict(id=key, name=name, latitude=lat, longitude=127, tags=tags)
        for key, name, lat, tags in rows
    ]}), encoding="utf-8")
    monkeypatch.setattr("momukbot.chat.telegram.nearby_reply", partial(nearby_reply, path=path))
    monkeypatch.delenv("MOMUK_OFFLINE_LLM_EXPLANATIONS", raising=False)
    prompts = []

    def generate(prompt):
        prompts.append(prompt)
        return json.dumps({
            "radius_m": 1000, "required_tags": [], "excluded_tags": ["국밥"],
            "preferred_tags": ["한식"], "supported": True,
        })

    bot = RecordingTelegramBot(make_settings(tmp_path), service=SimpleNamespace(
        agent=SimpleNamespace(generate=generate),
    ))
    chat = {"id": 123, "type": "private"}
    bot.handle_update({"message": {"chat": chat, "text": "/offlineask 1km 안, 국밥 제외, 한식 선호"}})
    assert bot.calls[-1][1]["reply_markup"]["keyboard"][0][0]["request_location"]
    bot.handle_update({"message": {"chat": chat, "location": {"latitude": 37, "longitude": 127}}})
    bot.process_job(bot.jobs.get_nowait())
    reply = bot.calls[-1][1]["text"]
    assert "제외 국밥" in reply
    assert reply.index("Fixture A") < reply.index("Fixture B") < reply.index("Fixture C")
    assert all(name not in reply for name in ("Fixture D", "Excluded soup", "Outside radius"))
    assert len(prompts) == 1 and "Fixture A" not in prompts[0]
    audit = json.loads((bot.settings.log_dir / "offline-rankings.jsonl").read_text())
    assert [row["id"] for row in audit["ranked"]] == ["a", "b", "c"]


def test_legacy_reminder_room_does_not_allow_regular_message(tmp_path: Path) -> None:
    tmp_path.joinpath("telegram_rooms.json").write_text(
        json.dumps({"reminder_chat_id": "-100999"}),
        encoding="utf-8",
    )
    bot = RecordingTelegramBot(make_settings(tmp_path, allowed_chat_ids=("123",)))

    bot.handle_update({"message": {"chat": {"id": -100999}, "text": "서면 맛집 추천"}})

    assert bot.jobs.empty()
    assert bot.calls == []


def test_copied_legacy_reminder_room_does_not_allow_regular_message(tmp_path: Path) -> None:
    tmp_path.joinpath("telegram_rooms.json").write_text(
        json.dumps(
            {
                "reminder_chat_id": "-100999",
                "reminder_chat_title": "생활알림방",
                "momuk_chat_id": "-100999",
                "momuk_chat_title": "생활알림방",
            }
        ),
        encoding="utf-8",
    )
    bot = RecordingTelegramBot(make_settings(tmp_path, allowed_chat_ids=("123",)))

    bot.handle_update({"message": {"chat": {"id": -100999}, "text": "서면 맛집 추천"}})

    assert bot.jobs.empty()
    assert bot.calls == []


def test_process_job_sends_typing_before_message() -> None:
    bot = RecordingTelegramBot(make_settings(allow_all_chats=True))

    bot.process_job(TelegramJob(chat_id="123", text="서면 맛집 추천"))

    assert bot.calls[0][0] == "sendChatAction"
    assert bot.calls[0][1]["action"] == "typing"
    assert bot.calls[1][0] == "sendMessage"


def test_private_unknown_message_sends_usage_guidance() -> None:
    bot = RecordingTelegramBot(make_settings(allow_all_chats=True), UnknownService())

    bot.process_job(TelegramJob(chat_id="123", text="뭐 먹지", chat_type="private"))

    assert bot.calls[0][0] == "sendChatAction"
    assert bot.calls[1][0] == "sendMessage"
    assert "지역" in str(bot.calls[1][1]["text"])
    assert "서면에서 해장 국밥 추천해줘" in str(bot.calls[1][1]["text"])


def test_group_unknown_message_stays_quiet() -> None:
    bot = RecordingTelegramBot(make_settings(allow_all_chats=True), UnknownService())

    bot.process_job(TelegramJob(chat_id="-100999", text="뭐 먹지", chat_type="group"))

    assert bot.calls[0][0] == "sendChatAction"
    assert len(bot.calls) == 1


def test_enqueue_job_rejects_duplicate_chat() -> None:
    bot = RecordingTelegramBot(make_settings(allow_all_chats=True))

    bot.enqueue_job(TelegramJob(chat_id="123", text="서면 맛집 추천"))
    bot.enqueue_job(TelegramJob(chat_id="123", text="이태원 맛집 추천"))

    assert bot.jobs.qsize() == 1
    assert bot.calls[0][0] == "sendMessage"
    assert "처리 중" in str(bot.calls[0][1]["text"])


def test_admin_chatid_command_responds_outside_allowed_chats(tmp_path: Path) -> None:
    bot = RecordingTelegramBot(
        make_settings(tmp_path, allowed_chat_ids=("123",), admin_user_ids=("42",))
    )

    bot.handle_update(
        {
            "message": {
                "from": {"id": 42},
                "chat": {"id": -100999, "type": "supergroup", "title": "맛집추천방"},
                "text": "/chatid",
            }
        }
    )

    assert bot.jobs.empty()
    assert bot.calls[0][0] == "sendMessage"
    assert bot.calls[0][1]["chat_id"] == "-100999"
    assert "chat_id: -100999" in str(bot.calls[0][1]["text"])
    assert "맛집추천방" in str(bot.calls[0][1]["text"])


def test_admin_can_register_chat_room_outside_allowed_chats(tmp_path: Path) -> None:
    bot = RecordingTelegramBot(
        make_settings(tmp_path, allowed_chat_ids=("123",), admin_user_ids=("42",))
    )

    bot.handle_update(
        {
            "message": {
                "from": {"id": 42},
                "chat": {"id": -100999, "type": "supergroup", "title": "맛집추천방"},
                "text": "/set_chat_room",
            }
        }
    )

    rooms = tmp_path.joinpath("telegram_rooms.json").read_text(encoding="utf-8")
    assert '"momuk_chat_id": "-100999"' in rooms
    assert '"momuk_chat_title": "맛집추천방"' in rooms
    assert '"registered_by_user_id": "42"' in rooms
    assert bot.jobs.empty()
    assert bot.calls[0][0] == "sendMessage"
    assert "이 봇의 사용 방으로 등록했습니다" in str(bot.calls[0][1]["text"])
    assert bot.calls[1][0] == "setMyCommands"
    assert bot.calls[1][1]["scope"] == {"type": "chat", "chat_id": "-100999"}


def test_legacy_momuk_room_command_still_registers_chat_room(tmp_path: Path) -> None:
    bot = RecordingTelegramBot(
        make_settings(tmp_path, allowed_chat_ids=("123",), admin_user_ids=("42",))
    )

    bot.handle_update(
        {
            "message": {
                "from": {"id": 42},
                "chat": {"id": -100999, "type": "supergroup", "title": "맛집추천방"},
                "text": "/set_momuk_room",
            }
        }
    )

    rooms = tmp_path.joinpath("telegram_rooms.json").read_text(encoding="utf-8")
    assert '"momuk_chat_id": "-100999"' in rooms
    assert bot.calls[0][0] == "sendMessage"
    assert "이 봇의 사용 방으로 등록했습니다" in str(bot.calls[0][1]["text"])


def test_register_chat_room_requires_confirm_before_overwriting_other_room(tmp_path: Path) -> None:
    tmp_path.joinpath("telegram_rooms.json").write_text(
        json.dumps(
            {
                "momuk_chat_id": "-100111",
                "momuk_chat_title": "기존맛집방",
                "momuk_chat_type": "supergroup",
            }
        ),
        encoding="utf-8",
    )
    bot = RecordingTelegramBot(
        make_settings(tmp_path, allowed_chat_ids=("123",), admin_user_ids=("42",))
    )

    bot.handle_update(
        {
            "message": {
                "from": {"id": 42},
                "chat": {"id": -100999, "type": "supergroup", "title": "새맛집방"},
                "text": "/set_chat_room",
            }
        }
    )

    rooms = json.loads(tmp_path.joinpath("telegram_rooms.json").read_text(encoding="utf-8"))
    assert rooms["momuk_chat_id"] == "-100111"
    assert bot.calls[0][0] == "sendMessage"
    assert "이미 다른 방" in str(bot.calls[0][1]["text"])
    assert "/set_chat_room confirm" in str(bot.calls[0][1]["text"])
    assert all(call[0] != "setMyCommands" for call in bot.calls)


def test_register_chat_room_confirm_overwrites_other_room(tmp_path: Path) -> None:
    tmp_path.joinpath("telegram_rooms.json").write_text(
        json.dumps(
            {
                "momuk_chat_id": "-100111",
                "momuk_chat_title": "기존맛집방",
                "momuk_chat_type": "supergroup",
            }
        ),
        encoding="utf-8",
    )
    bot = RecordingTelegramBot(
        make_settings(tmp_path, allowed_chat_ids=("123",), admin_user_ids=("42",))
    )

    bot.handle_update(
        {
            "message": {
                "from": {"id": 42},
                "chat": {"id": -100999, "type": "supergroup", "title": "새맛집방"},
                "text": "/set_chat_room confirm",
            }
        }
    )

    rooms = json.loads(tmp_path.joinpath("telegram_rooms.json").read_text(encoding="utf-8"))
    assert rooms["momuk_chat_id"] == "-100999"
    assert rooms["momuk_chat_title"] == "새맛집방"
    assert bot.calls[0][0] == "sendMessage"
    assert "이 봇의 사용 방으로 등록했습니다" in str(bot.calls[0][1]["text"])
    assert bot.calls[1][0] == "setMyCommands"


def test_non_admin_cannot_register_chat_room(tmp_path: Path) -> None:
    bot = RecordingTelegramBot(make_settings(tmp_path, admin_user_ids=("42",)))

    bot.handle_update(
        {
            "message": {
                "from": {"id": 7},
                "chat": {"id": -100999, "type": "supergroup", "title": "맛집추천방"},
                "text": "/set_chat_room",
            }
        }
    )

    assert not tmp_path.joinpath("telegram_rooms.json").exists()
    assert bot.jobs.empty()
    assert bot.calls == []


def test_old_reminder_room_command_is_not_handled(tmp_path: Path) -> None:
    bot = RecordingTelegramBot(make_settings(tmp_path, admin_user_ids=("42",)))

    bot.handle_update(
        {
            "message": {
                "from": {"id": 42},
                "chat": {"id": -100999, "type": "supergroup", "title": "이전명령테스트방"},
                "text": "/set_reminder_room",
            }
        }
    )

    assert not tmp_path.joinpath("telegram_rooms.json").exists()
    assert bot.jobs.empty()


def test_admin_commands_do_not_work_without_admin_allowlist(tmp_path: Path) -> None:
    bot = RecordingTelegramBot(make_settings(tmp_path, admin_user_ids=()))

    bot.handle_update(
        {
            "message": {
                "from": {"id": 42},
                "chat": {"id": -100999, "type": "supergroup", "title": "맛집추천방"},
                "text": "/chatid",
            }
        }
    )

    assert bot.jobs.empty()
    assert bot.calls == []


def test_unallowed_regular_message_is_ignored(tmp_path: Path) -> None:
    bot = RecordingTelegramBot(
        make_settings(tmp_path, allowed_chat_ids=("123",), admin_user_ids=("42",))
    )

    bot.handle_update(
        {
            "message": {
                "from": {"id": 42},
                "chat": {"id": -100999, "type": "supergroup", "title": "맛집추천방"},
                "text": "서면 맛집 추천",
            }
        }
    )

    assert bot.jobs.empty()
    assert bot.calls == []


def make_settings(
    tmp: Path | None = None,
    allowed_chat_ids: tuple[str, ...] = (),
    admin_user_ids: tuple[str, ...] = (),
    allow_all_chats: bool = False,
) -> Settings:
    tmp = tmp or Path("/tmp/momukbot-test")
    return Settings(
        telegram_bot_token="token",
        telegram_allowed_chat_ids=allowed_chat_ids,
        telegram_admin_user_ids=admin_user_ids,
        telegram_allow_all_chats=allow_all_chats,
        naver_client_id="",
        naver_client_secret="",
        naver_daily_soft_limit=10,
        blog_allowed_domains=("blog.naver.com",),
        agent_provider="codex_cli",
        codex_bin="codex",
        codex_workdir=tmp,
        codex_sandbox="read-only",
        codex_timeout_sec=60,
        default_count=30,
        state_dir=tmp,
        log_dir=tmp,
    )
