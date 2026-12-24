"""Protocol v1 messages and binary frame helpers (matching docs/protocol.md).

Client-to-server models are strict; server-to-client models ignore unknown
fields and keep unknown codes as strings for forward compatibility. Tokens,
invite codes, caption text, and spelling hints stay out of ``repr``, and
``ProtocolError`` never quotes message values.
"""

import json
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from polyglotic_desktop.core.releases.identity import PROTOCOL

Channel = Literal[
    "win-x64-alpha",
    "win-x64-beta",
    "win-x64-stable",
    "macos-arm64-alpha",
    "macos-arm64-beta",
    "macos-arm64-stable",
    "linux-x64-alpha",
    "linux-x64-beta",
    "linux-x64-stable",
]
MacOs = Annotated[str, StringConstraints(pattern=r"^macos-[1-9][0-9]{0,2}$")]
LinuxOs = Annotated[str, StringConstraints(pattern=r"^linux-[1-9][0-9]{0,2}$")]
Os = Literal["windows-10", "windows-11"] | MacOs | LinuxOs
Purpose = Literal["listen", "sync"]
Category = Literal[
    "browser", "video", "call", "game", "music", "system", "other", "mic"
]
Status = Literal["new", "learning", "known", "ignored"]
UsageValue = bool | int | float | str


def at(moment: datetime) -> str:
    """Format ``moment`` as RFC 3339 UTC with milliseconds and ``Z`` (naive = UTC)."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    text = moment.astimezone(UTC).isoformat(timespec="milliseconds")
    return text.replace("+00:00", "Z")


def parse_at(text: str) -> datetime:
    """Parse a protocol timestamp as an aware UTC datetime."""
    return datetime.fromisoformat(text).astimezone(UTC)


class ProtocolError(ValueError):
    """Unreadable server message (names message and fields, never values)."""


class Message(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


# --- From the app ------------------------------------------------------------


class HelloAuth(Message):
    device_token: str = Field(repr=False)


class Hello(Message):
    type: Literal["hello"] = "hello"
    protocol: int = PROTOCOL
    app_version: str
    install_id: str
    channel: Channel
    os: Os
    purpose: Purpose = "listen"
    auth: HelloAuth
    resume: str | None = None
    """The listening session lost to the network, to resume; left out on a first connection."""
    time_zone: str | None = None
    live_translation: bool | None = None


class Settings(Message):
    """`spelling_hints` are for recognition only: never logged."""

    type: Literal["settings"] = "settings"
    spoken_language: str = "detect"
    targets: tuple[str, ...]
    second_languages: dict[str, str] = {}
    spelling_hints: tuple[str, ...] = Field(default=(), repr=False)
    translate_live: bool = True
    join_pause_fragments: bool = False


class Source(Message):
    """Per-source target/spoken overrides (``None`` inherits session settings)."""

    id: str
    category: Category
    targets: tuple[str, ...] | None = None
    """None inherits session settings; empty means not translated ("Original only")."""
    spoken_language: str | None = None


class SpeechHeader(Message):
    """JSON header of a binary speech frame."""

    type: Literal["speech"] = "speech"
    caption_id: str
    kind: Literal["live", "finished"]
    section: int | None = None
    source: Source
    speech_start: float
    speech_end: float
    replaces: tuple[str, ...] = ()
    codec: Literal["ogg_opus", "pcm_s16le"] = "ogg_opus"
    sample_rate: Literal[16000] = 16000
    cut_before: bool | None = None
    """Speech was cut at `speech_start` while ongoing: no margin there. None leaves it out (false)."""
    cut_after: bool | None = None
    """Speech continues past `speech_end`: no margin there, text left open. None leaves it out (false)."""
    seq: int | None = None
    """App's frame sequence number in the session: echoed in the answer's `trace`."""


class RecheckHeader(Message):
    """Header for rechecking a finished line (audio must never be logged)."""

    type: Literal["recheck"] = "recheck"
    caption_id: str
    source: Source
    speech_start: float
    speech_end: float
    spoken_language: str = "detect"
    targets: tuple[str, ...]
    second_languages: dict[str, str] = {}
    codec: Literal["ogg_opus", "pcm_s16le"] = "ogg_opus"
    sample_rate: Literal[16000] = 16000


class Withdraw(Message):
    type: Literal["withdraw"] = "withdraw"
    caption_id: str
    reason: Literal["mic_bleed"] = "mic_bleed"


class Ping(Message):
    type: Literal["ping"] = "ping"


class LearningEvent(Message):
    """Entry IDs and times only (never surrounding sentence text)."""

    id: str | None = None
    kind: Literal["looked_up", "saved", "unsaved", "status", "lookup_empty"]
    entry_id: str | None = None
    at: str | None = None
    status: Status | None = None
    language: str | None = None
    word: str | None = Field(default=None, repr=False)

    @model_validator(mode="after")
    def fields_match_kind(self) -> "LearningEvent":
        if self.kind == "lookup_empty":
            if self.language is None or self.word is None:
                raise ValueError("lookup_empty needs language and word")
            if {self.id, self.entry_id, self.at, self.status} != {None}:
                raise ValueError("lookup_empty carries only language and word")
        elif self.id is None or self.entry_id is None or self.at is None:
            raise ValueError("learning entry events need id, entry_id and at")
        elif self.language is not None or self.word is not None:
            raise ValueError("learning entry events carry no language or word")
        elif (self.kind == "status") != (self.status is not None):
            raise ValueError("status goes with kind status, and only there")
        return self


class Learning(Message):
    type: Literal["learning"] = "learning"
    batch: str | None = None
    events: tuple[LearningEvent, ...]

    @model_validator(mode="after")
    def old_events_need_batch(self) -> "Learning":
        if any(e.kind == "lookup_empty" for e in self.events):
            if self.batch is not None or len(self.events) != 1:
                raise ValueError("lookup_empty must be sent alone without a batch")
        elif self.batch is None:
            raise ValueError("learning entry events need a batch")
        return self


class LearningSync(Message):
    type: Literal["learning_sync"] = "learning_sync"
    since: str | None = None


class LearningDelete(Message):
    type: Literal["learning_delete"] = "learning_delete"


class ExposureDay(Message):
    """One finished UTC day's counts per entry ID."""

    date: str
    counts: dict[str, int]


class Exposures(Message):
    type: Literal["exposures"] = "exposures"
    batch: str
    days: tuple[ExposureDay, ...]


class Agreement(Message):
    """The tester agreement accepted on this PC (since 2026-11-08): its version and when."""

    version: str
    at: str


class Consent(Message):
    type: Literal["consent"] = "consent"
    id: str
    at: str
    usage: bool
    crashes: bool
    exposures: bool
    word_gaps: bool | None = None
    agreement: Agreement | None = None  # left out when None (an older choice)


class UsageEvent(Message):
    id: str
    name: str
    v: int
    at: str
    props: dict[str, UsageValue]


class Usage(Message):
    type: Literal["usage"] = "usage"
    batch: str
    events: tuple[UsageEvent, ...]


class RedeemRequest(Message):
    """`POST /v1/redeem`'s body."""

    invite_code: str = Field(repr=False)
    install_id: str
    app_version: str
    channel: Channel
    os: Os


FeedbackKind = Literal["problem", "suggestion", "question", "work_with_us"]


class FeedbackRequest(Message):
    """``POST /v1/feedback`` body (user text, reply address, and log stay out of repr)."""

    id: str
    at: str
    kind: FeedbackKind
    text: str = Field(repr=False, max_length=5000)
    reply_to: str | None = Field(default=None, repr=False, max_length=254)
    app_version: str
    os: Os
    os_version: str = Field(max_length=32)
    session_id: str | None = None
    log: str | None = Field(default=None, repr=False, max_length=512 * 1024)


class ReportCaption(Message):
    """Caption included in a problem report (text kept out of ``repr``)."""

    caption_id: str
    source_id: str
    by_you: bool = False
    live: bool = False
    language: str | None = None
    started_at: str
    updated_at: str
    original: str = Field(repr=False, max_length=5000)
    translations: dict[str, str] = Field(default_factory=dict, repr=False)
    checked: bool = False


class ReportSpeech(Message):
    """One finished caption's base64 Ogg Opus audio."""

    caption_id: str
    source_id: str
    category: Category
    speech_start: float
    speech_end: float
    codec: Literal["ogg_opus"] = "ogg_opus"
    data: str = Field(repr=False)


class ProblemReportRequest(Message):
    """``POST /v1/problem-reports`` body (user text, captions, and audio stay out of repr)."""

    id: str
    at: str
    text: str = Field(default="", repr=False, max_length=5000)
    app_version: str
    os: Os
    os_version: str = Field(max_length=32)
    session_id: str | None = None
    log: str | None = Field(default=None, repr=False, max_length=512 * 1024)
    settings: dict[str, Any] | None = Field(default=None, repr=False)
    facts: dict[str, Any] | None = Field(default=None, repr=False)
    captions: list[ReportCaption] | None = Field(
        default=None, repr=False, max_length=500
    )
    speech: list[ReportSpeech] | None = Field(default=None, repr=False, max_length=500)


class ProblemReportResponse(Message):
    id: str


# --- From the server ---------------------------------------------------------


class FeedbackResponse(Message):
    """`POST /v1/feedback`'s answer: stored."""

    id: str


class Limits(Message):
    """Protocol v1 session limits."""

    speech_frame_bytes: int = 262_144
    speech_header_bytes: int = 4096
    text_message_bytes: int = 65_536
    messages_per_second: int = 20
    targets: int = 2
    spelling_hints: int = 100
    spelling_hint_chars: int = 64
    learning_events: int = 500
    usage_events: int = 100
    speech_seconds_per_minute: int = 600
    ping_seconds: int = 25


class PlanNext(Message):
    """What happens to the plan at `at`: the tier then, and why."""

    at: str
    tier: str
    reason: str


class PlanMessage(Message):
    """The one billing line the server says the app may show, by code."""

    code: str
    at: str | None = None
    action: str | None = None


class AlphaState(Message):
    """Optional alpha period metadata on ``PlanState``."""

    ends_at: str
    notice_from: str
    signed_in: bool


class PlanState(Message):
    """Server-authoritative plan state (unknown codes kept as strings)."""

    tier: str
    source: str
    status: str
    until: str | None = None
    next: PlanNext | None = None
    paid_at: str | None = None
    period: str | None = None
    free_minutes: float | None = None
    message: PlanMessage | None = None
    actions: tuple[str, ...] = ()
    alpha: AlphaState | None = None


class LimitReached(Message):
    """Listening stopped because allowance or Plus ended (unknown codes kept as strings)."""

    type: Literal["limit_reached"] = "limit_reached"
    kind: str
    ended_at: str | None = None
    source: str | None = None
    reason: str | None = None
    action: str | None = None
    plan: PlanState | None = None


class Plan(PlanState):
    """The plan again, whenever it changes while a session is open."""

    type: Literal["plan"] = "plan"


class AllowanceUpdate(Message):
    type: Literal["allowance_update"] = "allowance_update"
    allowance_percent: int = Field(strict=True, ge=0, le=100)
    percent_left: int | None = Field(None, strict=True, ge=0, le=100)
    resets_at: datetime | None = None

    @property
    def left(self) -> int:
        """The percentage left: `percent_left` (the open beta's round 2),
        or the older `allowance_percent` from a server before it."""
        left = self.percent_left
        return self.allowance_percent if left is None else left


class AllowanceExhausted(Message):
    type: Literal["allowance_exhausted"] = "allowance_exhausted"
    allowance_percent: Literal[0] = 0
    resets_at: datetime | None = None

    @property
    def left(self) -> int:
        return 0


class RegistrationRequired(Message):
    type: Literal["registration_required"] = "registration_required"


class CrossBorderConsentRequired(Message):
    type: Literal["cross_border_consent_required"] = "cross_border_consent_required"
    wording_version: str


class MaintenanceWindow(Message):
    starts_at: str
    ends_at: str


class Maintenance(Message):
    type: Literal["maintenance"] = "maintenance"
    window: MaintenanceWindow | None = None


class Welcome(Message):
    type: Literal["welcome"] = "welcome"
    protocol: int
    server_version: str
    min_app_version: str
    session_id: str
    cohort: str
    channel: str
    features: dict[str, bool | int | str] = {}
    minutes_left: float | None = None
    limits: Limits = Limits()
    live_interval_min: float | None = None
    account_id: str | None = None
    learning_epoch: str | None = None
    resumed: bool = False
    plan: PlanState | None = None
    source_fields: tuple[str, ...] = ()
    server_time: str | None = None
    maintenance: MaintenanceWindow | None = None


class UpdateRequired(Message):
    type: Literal["update_required"] = "update_required"
    min_app_version: str


class AuthFailed(Message):
    type: Literal["auth_failed"] = "auth_failed"
    reason: str
    retry_after: int | None = None


class ServerBusy(Message):
    type: Literal["server_busy"] = "server_busy"
    retry_after: int
    reason: str | None = None
    until: str | None = None


class TooManySessions(Message):
    type: Literal["too_many_sessions"] = "too_many_sessions"
    limit: int
    retry_after: int


class Pong(Message):
    type: Literal["pong"] = "pong"


class Pace(Message):
    """Live updates at most every `live_interval_min` seconds (None: as the
    user chose)."""

    type: Literal["pace"] = "pace"
    live_interval_min: float | None = None


class Link(Message):
    original: tuple[int, int]
    translation: tuple[int, int]
    key: bool
    confidence: float
    original_pos: str | None = None
    translation_pos: str | None = None


class WordTime(Message):
    """Word span in ``original`` with ``start``/``end`` on the app's speech clock."""

    original: tuple[int, int]
    start: float
    end: float


class Clause(Message):
    original: str = Field(repr=False)
    translations: dict[str, str] = Field(default={}, repr=False)
    links: dict[str, tuple[Link, ...]] = {}
    written_in: dict[str, str] | None = None
    words: tuple[WordTime, ...] | None = Field(default=None, repr=False)


class UnansweredSpeech(Message):
    seq: int
    why: str


class UpdateTrace(Message):
    """Per-frame server timing (milliseconds, counts, and sequence numbers only)."""

    seq: int
    waited_ms: int = 0
    queued: int = 0
    stages_ms: dict[str, int] = {}
    server_ms: int = 0
    unanswered: tuple[UnansweredSpeech, ...] = ()


class CaptionUpdate(Message):
    """Carries caption text: never logged."""

    type: Literal["caption_update"] = "caption_update"
    caption_id: str
    source_id: str
    kind: Literal["live", "finished", "withdrawn"]
    reason: str | None = None
    language: str | None = None
    languages_heard: tuple[str, ...] | None = None
    clauses: tuple[Clause, ...] | None = None
    replaces: tuple[str, ...] | None = None
    continues: str | None = None
    processing_ms: int | None = None
    established: int | None = None
    trace: UpdateTrace | None = None


class TranslatedClause(Message):
    translations: dict[str, str] = Field(repr=False)
    written_in: dict[str, str] = Field(default={}, repr=False)


class LiveTranslation(Message):
    type: Literal["live_translation"] = "live_translation"
    source_id: str
    caption_id: str
    seq: int
    clauses: tuple[TranslatedClause, ...] = Field(repr=False)


class RecheckResult(Message):
    """The answer to a recheck. `outcome` is kept as a string: one this app
    doesn't know is taken as a failure. Carries caption text: never logged."""

    type: Literal["recheck_result"] = "recheck_result"
    caption_id: str
    outcome: str
    language: str | None = None
    languages_heard: tuple[str, ...] | None = None
    clauses: tuple[Clause, ...] | None = None
    reason: str | None = None
    retry_after: int | None = None
    processing_ms: int | None = None


class Minutes(Message):
    type: Literal["minutes"] = "minutes"
    used: float
    left: float | None = None
    period: str = ""


class Notice(Message):
    type: Literal["notice"] = "notice"
    code: str


class Error(Message):
    type: Literal["error"] = "error"
    code: str
    fatal: bool = False
    caption_id: str | None = None
    kind: str | None = None
    batch: str | None = None
    retry_after: int | None = None


class Received(Message):
    type: Literal["received"] = "received"
    batch: str | None = None
    id: str | None = None


class StatusState(Message):
    entry_id: str
    status: str
    at: str


class SavedState(Message):
    entry_id: str
    saved: bool
    at: str


class DeletionState(Message):
    generation: int
    at: str


class LearningState(Message):
    type: Literal["learning_state"] = "learning_state"
    cursor: str
    more: bool = False
    statuses: tuple[StatusState, ...] = ()
    saved_words: tuple[SavedState, ...] = ()
    deletion: DeletionState | None = None


class LearningDeleted(Message):
    type: Literal["learning_deleted"] = "learning_deleted"


class RedeemResponse(Message):
    device_token: str = Field(repr=False)
    cohort: str


class HttpError(Message):
    error: str
    retry_after: int | None = None
    reason: str | None = None


FROM_SERVER: dict[str, type[Message]] = {
    "welcome": Welcome,
    "update_required": UpdateRequired,
    "auth_failed": AuthFailed,
    "server_busy": ServerBusy,
    "too_many_sessions": TooManySessions,
    "pong": Pong,
    "pace": Pace,
    "caption_update": CaptionUpdate,
    "live_translation": LiveTranslation,
    "recheck_result": RecheckResult,
    "minutes": Minutes,
    "notice": Notice,
    "error": Error,
    "received": Received,
    "learning_state": LearningState,
    "learning_deleted": LearningDeleted,
    "plan": Plan,
    "limit_reached": LimitReached,
    "allowance_update": AllowanceUpdate,
    "allowance_exhausted": AllowanceExhausted,
    "registration_required": RegistrationRequired,
    "cross_border_consent_required": CrossBorderConsentRequired,
    "maintenance": Maintenance,
}


# --- Reading and writing -----------------------------------------------------


def dump(message: Message) -> dict[str, Any]:
    """A message as JSON-ready data, `type` first; fields that are None are
    left out (a finished caption's speech has no `section`)."""
    return message.model_dump(mode="json", exclude_none=True)


def encode(message: Message) -> str:
    """A message from the app, as a WebSocket text frame (or an HTTP body)."""
    return json.dumps(dump(message), ensure_ascii=False, separators=(",", ":"))


def decode(text: str | bytes) -> Message | None:
    """A text frame from the server as its message, or None if it's of a
    type this app doesn't read. Raises ProtocolError if it isn't a message,
    or a known type's fields aren't valid."""
    try:
        data = json.loads(text)
    except ValueError:
        raise ProtocolError("a text frame that isn't JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("type"), str):
        raise ProtocolError("a text frame without a message type")
    model = FROM_SERVER.get(data["type"])
    if model is None:
        return None
    return validate(model, data)


def validate[M: Message](model: type[M], data: object) -> M:
    """`data` as a `model`, or ProtocolError naming the fields that are wrong
    (never their values: they could be caption text or a token)."""
    try:
        return model.model_validate(data)
    except ValidationError as error:
        fields = sorted(
            {".".join(str(part) for part in e["loc"]) or "-" for e in error.errors()}
        )
        raise ProtocolError(
            f"{model.__name__} not valid: {', '.join(fields)}"
        ) from None


def _binary_frame(header: Message, audio: bytes) -> bytes:
    encoded = encode(header).encode("utf-8")
    return len(encoded).to_bytes(4, "big") + encoded + audio


def speech_frame(header: SpeechHeader, audio: bytes) -> bytes:
    """Encode a binary speech frame: 4-byte big-endian length, UTF-8 JSON header, audio."""
    return _binary_frame(header, audio)


def recheck_frame(header: RecheckHeader, audio: bytes) -> bytes:
    """Encode a binary recheck frame with the same layout as ``speech_frame``."""
    return _binary_frame(header, audio)


def read_speech_frame(frame: bytes) -> tuple[SpeechHeader, bytes]:
    """A speech frame's header and audio (the server's side; for tests and
    test servers)."""
    if len(frame) < 4:
        raise ProtocolError("a speech frame shorter than its length")
    length = int.from_bytes(frame[:4], "big")
    if not 0 < length <= len(frame) - 4:
        raise ProtocolError("a speech frame whose header length doesn't fit")
    header = validate(SpeechHeader, json.loads(frame[4 : 4 + length]))
    return header, frame[4 + length :]
