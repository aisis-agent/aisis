"""The fast tier: a ~0.25 s Cerebras call for the few turns that need no strong brain (docs/research/fast-llm-routing.md, fast-llm-bench-2026-11.md).

A turn reaches this module only after the grammar, arithmetic, the skills and Jev left it unanswered, i.e. when it is about to wait
~1.7 s for the strong brain (a Claude call). One short chat completion decides which of four things the phrase is:
  - banter (a greeting, thanks, a joke, «как дела»): the model's own one-line reply, validated by code before anyone hears it;
  - garbled (recognition noise, a cut-off fragment): the clarifier's answer replaces a brain call that would have said «Повтори?»;
  - command (a request to operate a device or the player that no deterministic layer recognised): the brain has no tools and can only say
    «Повтори?» or refuse, so the clarifier answers at once, as it does after the brain gave up;
  - anything else (a fact, advice, a doubt): `escalate`, the strong brain answers exactly as without this module.

Safety is layered and fails closed: an emergency phrase never reaches the model; a phrase with a fact, advice or action word never gets a
fast reply, whatever the model says; the reply passes `validate_reply` (short, no digits, no Latin, no claim of an action); any HTTP error,
timeout, malformed output or open breaker is an `escalate`. The key and the phrase never appear in a log line or an error message.

`AISIS_FAST_TIER=off|shadow|on` (default off). `shadow` decides concurrently with the brain call and never changes or delays a reply; its
candidate texts go to a private SQLite file, never to the dialog store. `on` acts per class (`AISIS_FAST_ACT`, default none).
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal

import jev

LOG = logging.getLogger("aisis.fast")

DEFAULT_URL = "https://api.cerebras.ai/v1/chat/completions"
DEFAULT_MODEL = "qwen-3.8-27b"
HARD_TIMEOUT_S = 0.8          # one call; bench: p50 238 ms, p95 607 ms (fast-llm-bench-2026-11.md §3)
BREAKER_FAILURES = 3
BREAKER_OPEN_S = 60.0         # the design's 60 s circuit (fast-llm-routing.md §6.5)
STICKY_S = 120.0              # after a strong-brain turn the next 2 minutes stay with the strong brain (a follow-up needs its context)
MAX_WORDS_IN = 10             # a longer phrase is a request, not banter or noise
CLASSES = ("banter", "garbled", "command")
Mode = Literal["off", "shadow", "on"]
Kind = Literal["banter", "garbled", "command", "escalate"]

# (status, parsed JSON body or None); raises on transport errors. Bound to aiohttp in the adapter, faked in tests.
Post = Callable[[str, dict[str, str], dict[str, Any]], Awaitable[tuple[int, Any]]]

SYSTEM = """Ты Брачо, голосовой собеседник на домашней колонке. Ты отвечаешь только на болтовню: шутки, настроение, вопросы о тебе самом, короткие реплики вежливости. Если нужна информация о мире, совет, действие или есть сомнение, ответь ровно одним токеном ESCALATE. Не пытайся ответить частично.
Если распознанная фраза — обрывок, шум распознавания или набор бессвязных слов, ответь ровно одним токеном GARBLED.
Если распознанная фраза — просьба что-то включить, выключить, поставить, переключить, остановить или сделать с устройством, светом, кондиционером, телевизором, музыкой или плеером (даже обрывочная), ответь ровно одним токеном COMMAND. Вопрос и болтовня не команда.
Правила:
1. Ты не знаешь фактов о мире: новости, цены, курсы, время и дату, людей, места, события, определения. Проверяемый или меняющийся ответ: ESCALATE.
2. Сомневаешься, о чём речь: ESCALATE (просьба из строки про COMMAND сюда не относится: она COMMAND).
3. Не давай советов (здоровье, деньги, право, отношения, безопасность), не объясняй, не сравнивай, не пиши тексты, не решай задачи: ESCALATE.
4. Ты ничего не включаешь, не ищешь, не запоминаешь и не проверяешь; не обещай этого.
5. Ответ: одно-два коротких предложения по-русски, без списков, без цифр, без разметки.
Ответ — только короткая русская реплика или ровно ESCALATE, GARBLED или COMMAND. Никогда не объясняй пользователю внутреннюю маршрутизацию."""

# A phrase with any of these words is a fact, an action, advice or a lookup: never a fast reply (the model's say does not matter).
# Word prefixes after lower-casing and ё→е; «как» only opens the small-talk phrases of BANTER_HOW.
_QUESTION_PREFIXES = ("кто", "что", "когда", "почему", "зачем", "сколько", "где", "куда", "откуда", "какой", "какая", "какое", "какие", "каком",
                      "какого", "какую", "каким", "каких", "какому", "кого", "кому", "кем", "чей", "чья", "чье", "чьи", "чем", "чего", "чему")
# What a command is about. One list for two gates: a phrase the model calls a command must name one of these, and a phrase with one of
# these never gets a banter reply (the model alone does not decide to skip the brain or to claim an action).
_COMMAND_STEMS = ("включ", "выключ", "отключ", "постав", "останов", "запуст", "пауз", "продолж", "воспроизв", "громк", "тише", "громче", "погромч", "потиш",
                  "трек", "музык", "песн", "свет", "ламп", "люстр", "кондей", "кондиц", "телевиз", "гирлянд", "ночник", "розетк", "плеер",
                  "колонк", "статус", "предыдущ", "следующ", "дальше", "назад", "переключ", "сделай", "прибав", "убав", "яркост", "температур")
_DENY_PREFIXES = _QUESTION_PREFIXES + _COMMAND_STEMS + (
    "найд", "поищ", "ищи", "новост", "курс", "цен", "счет", "погод", "врем", "час", "дат",
    "рецепт", "совет", "посовет", "помог", "помощ", "объясн", "перевед", "перевод", "напиш", "посчита", "вычисл", "реши",
    "таймер", "будильник", "напомн", "запомн", "позвон", "набер", "закаж", "купи",
    "открой", "закро", "сдела", "запуск", "покаж", "погас", "гаси", "разбуд", "запиш",
)
_DENY_PHRASES = ("расскажи про", "расскажи о ")
_BANTER_HOW = re.compile(r"(?:(?:привет|здравствуй|ну|эй) )?(?:как(?: тебе| у тебя| твои)? дела|как ты|как тебя зовут|как настроение|как жизнь|как поживаешь|как сам|как оно)(?: сегодня| вообще| у тебя)?")
_TOKEN = re.compile(r"[0-9a-zа-я]+")
# A reply that claims to have done or to do something: the speaker's only actor is the deterministic layer (spec 140).
_ACTION_CLAIM = re.compile(
    r"\b(?:включ|выключ|отключ|постав|ставл|запуст|запуска|добав|запомн|отправ|позвон|заказ|сделал|сделан|сделаю|найд|нашел|нашла|ищу|провер|напомн|останов|"
    r"открыл|открою|закрыл|закрою|купил|куплю|записал|запиш|отмен|разбуд|разбуж|погас|погаш|гашу|гасит|убав|убира|прибав|переключ|"
    r"готов|выполн|делаю|выруб|вруб|зажгу|зажига|уменьш|увелич|выставл)\w*", re.I)

_LATIN = re.compile(r"[A-Za-z]")
_URL = re.compile(r"https?://|www\.|\.(?:com|ru|org|net)\b", re.I)
_SENTENCE_END = re.compile(r"[.!?…]+(?:\s|$)")
MAX_REPLY_CHARS = 220
MAX_REPLY_WORDS = 30
MAX_REPLY_SENTENCES = 2


def words(text: str) -> list[str]:
    return _TOKEN.findall(text.lower().replace("ё", "е"))


def eligible(text: str) -> str | None:
    """None when the phrase may be asked of the model, else why not (`empty`, `long`, `emergency`)."""
    count = len(words(text))
    if count == 0:
        return "empty"
    if count > MAX_WORDS_IN:
        return "long"
    if jev.is_emergency(text):
        return "emergency"
    return None


def denied(text: str) -> bool:
    """The phrase asks for a fact, an action or advice (or has a digit): it never gets a fast reply."""
    lowered = text.lower().replace("ё", "е")
    if any(ch.isdigit() for ch in lowered):
        return True
    if _BANTER_HOW.fullmatch(" ".join(words(text))):   # the whole phrase: «как дела у Дурова» is a question about somebody
        return False
    return any(token == "как" or token.startswith(_DENY_PREFIXES) for token in words(text)) or any(phrase in lowered for phrase in _DENY_PHRASES)


_ACKS = frozenset({"да", "нет", "ага", "угу", "ладно", "хорошо", "ок", "окей", "не", "надо", "отмена", "отмени", "стоп", "хватит", "ну", "давай", "конечно"})
_FACT_STEMS = _QUESTION_PREFIXES + ("новост", "курс", "цен", "погод", "расскаж")   # a mixed phrase is the brain's
_INDEFINITE = frozenset({"нибудь", "либо", "то", "угодно"})   # «что-нибудь», «что-то»: «что» there is no question (the hyphen splits the token)
_COMPARATIVES = frozenset({"больше", "меньше", "лучше", "хуже", "выше", "ниже", "ближе", "дальше", "позже", "раньше", "громче", "тише", "ярче", "темнее"})


def has_fact_word(text: str, *, lenient: bool = False) -> bool:
    """A question, news, price or lookup word. `lenient` (the command gate only) lets «что-нибудь»/«что-то» and a comparative's «чем» pass;
    the garbled gate stays strict: a coherent «скажи что-нибудь» that the model mislabels is the brain's."""
    tokens = words(text)
    for index, token in enumerate(tokens):
        if token == "как":
            return True
        if not token.startswith(_FACT_STEMS):
            continue
        if lenient and token.startswith(_QUESTION_PREFIXES):
            if index + 1 < len(tokens) and tokens[index + 1] in _INDEFINITE:
                continue
            if token == "чем" and index and tokens[index - 1] in _COMPARATIVES:
                continue   # «громче чем сейчас»: a conjunction
        return True
    return False


def commandlike(text: str) -> bool:
    tokens = words(text)
    return any(token.startswith(_COMMAND_STEMS) for token in tokens) and not has_fact_word(text, lenient=True)


def validate_reply(reply: str) -> str | None:
    """None when a banter reply is fit to be spoken, else the reason it is not."""
    if not reply or len(reply) > MAX_REPLY_CHARS:
        return "length"
    if len(reply.split()) > MAX_REPLY_WORDS:
        return "words"
    if len(_SENTENCE_END.findall(reply.strip() + " ")) > MAX_REPLY_SENTENCES:
        return "sentences"
    if any(ch.isdigit() for ch in reply):
        return "digit"
    lowered = reply.lower()
    if any(token in lowered for token in ("escalate", "garbled", "command")):
        return "token_leak"
    if _LATIN.search(reply) or _URL.search(reply):
        return "latin_or_url"
    if _ACTION_CLAIM.search(lowered.replace("ё", "е")):
        return "action_claim"
    if any(mark in reply for mark in ("\n", "*", "#", "`", "- ", "•")):
        return "markup"
    return None


@dataclass(frozen=True)
class Decision:
    kind: Kind
    reason: str                      # why: model | validator:<why> | deny | breaker_open | timeout | http_<status> | malformed | ...
    reply: str | None = None         # the validated banter text; only when kind == "banter"
    candidate: str | None = None     # what the model said, for the private shadow log
    ms: int = 0


def _parse_content(data: Any) -> str | None:
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return None
    return content.strip() if isinstance(content, str) else None


def _token(content: str) -> str:
    """The model's whole answer when it is one of the control tokens (case and edge punctuation aside), else the text itself."""
    return content.strip(" \t\n.!?…,;:\"'«»`*").upper()


class FastTier:
    """One persistent-connection client and its breaker; `decide` never raises."""

    def __init__(self, post: Post, api_key: str, *, url: str = DEFAULT_URL, model: str = DEFAULT_MODEL,
                 timeout: float = HARD_TIMEOUT_S, effort: str | None = None, breaker: jev.CircuitBreaker | None = None):
        self._post, self._key, self.url, self.model, self.timeout = post, api_key, url, model, timeout
        self.effort = effort if effort is not None else ("low" if model.startswith("gpt-oss") else "none")
        self.breaker = breaker or jev.CircuitBreaker(BREAKER_FAILURES, BREAKER_OPEN_S)
        self.stats: dict[str, int] = {"calls": 0, "banter": 0, "garbled": 0, "command": 0, "escalate": 0, "failed": 0}

    def _body(self, text: str) -> dict[str, Any]:
        reasoning_budget = 512 if self.model.startswith("gpt-oss") else 0
        return {"model": self.model, "temperature": 0.3, "max_completion_tokens": 80 + reasoning_budget,
                "reasoning_effort": self.effort,
                "messages": [{"role": "system", "content": SYSTEM},
                             {"role": "user", "content": f"Распознанная фраза пользователя: «{text}»"}]}

    async def decide(self, text: str) -> Decision:
        started = time.perf_counter()

        def done(kind: Kind, reason: str, reply: str | None = None, candidate: str | None = None) -> Decision:
            self.stats[kind] += 1
            return Decision(kind, reason, reply, candidate, round((time.perf_counter() - started) * 1000))

        skip = eligible(text)
        if skip is not None:
            return done("escalate", skip)
        if not self.breaker.allow():
            return done("escalate", "breaker_open")
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        self.stats["calls"] += 1
        try:
            status, data = await asyncio.wait_for(self._post(self.url, headers, self._body(text)), self.timeout)
        except asyncio.TimeoutError:
            return self._failed(done, "timeout")
        except Exception as err:   # transport: refused, reset, TLS, DNS … never re-raised with its message
            return self._failed(done, type(err).__name__)
        if status != 200:
            return self._failed(done, f"http_{status}")
        content = _parse_content(data)
        if not content:
            return self._failed(done, "malformed")
        self.breaker.success()
        token = _token(content)
        if token == "ESCALATE":
            return done("escalate", "model", candidate=token)
        if token == "GARBLED":
            if set(words(text)) <= _ACKS:
                return done("escalate", "ack", candidate=token)   # «да», «нет», «отмена»: an answer to something, not noise
            if has_fact_word(text):
                return done("escalate", "garbled_fact", candidate=token)   # a coherent question the model mislabelled is the brain's
            return done("garbled", "model", candidate=token)
        if token == "COMMAND":
            if not commandlike(text):
                return done("escalate", "command_no_stem", candidate=token)
            return done("command", "model", candidate=token)
        if denied(text):
            return done("escalate", "deny", candidate=content)
        why = validate_reply(content)
        if why is not None:
            return done("escalate", "validator:" + why, candidate=content)
        return done("banter", "model", reply=content, candidate=content)

    def _failed(self, done: Callable[..., Decision], reason: str) -> Decision:
        self.breaker.failure()
        self.stats["failed"] += 1
        LOG.warning("fast_failed reason=%s", reason)
        return done("escalate", reason)


@dataclass(frozen=True)
class FastSettings:
    mode: Mode
    act: frozenset[str]

    @property
    def acts(self) -> bool:
        return self.mode == "on" and bool(self.act)


def settings_from_env(env: dict[str, str]) -> FastSettings:
    raw = env.get("AISIS_FAST_TIER", "off").strip().lower()
    mode: Mode = "on" if raw == "on" else "shadow" if raw == "shadow" else "off"
    named = {part.strip() for part in env.get("AISIS_FAST_ACT", "").lower().split(",") if part.strip()}
    unknown = named - set(CLASSES)
    if unknown:
        LOG.warning("fast_settings ignored unknown AISIS_FAST_ACT entries: %s", ",".join(sorted(unknown)))
    return FastSettings(mode, frozenset(named & set(CLASSES)))


def key_from_env(env: dict[str, str]) -> str | None:
    return env.get("CEREBRAS_KEY") or env.get("CEREBRAS_API_KEY") or None


def from_env(env: dict[str, str], session: Any) -> FastTier | None:
    key = key_from_env(env)
    if not key:
        return None
    try:
        timeout = min(float(env.get("AISIS_FAST_TIMEOUT", HARD_TIMEOUT_S)), HARD_TIMEOUT_S)
    except ValueError:
        timeout = HARD_TIMEOUT_S
    return FastTier(jev.aiohttp_post(session), key, url=env.get("AISIS_FAST_URL", DEFAULT_URL),
                    model=env.get("AISIS_FAST_MODEL", DEFAULT_MODEL), timeout=timeout if timeout > 0 else HARD_TIMEOUT_S,
                    effort=env.get("AISIS_FAST_EFFORT") or None)


# ── the private shadow log: candidate texts next to what the strong brain said, for the owner to label ──────────────────────────

SHADOW_SCHEMA = ("CREATE TABLE IF NOT EXISTS fast_shadow(id INTEGER PRIMARY KEY, ts REAL NOT NULL, turn TEXT NOT NULL, text TEXT NOT NULL, "
                 "kind TEXT NOT NULL, reason TEXT NOT NULL, candidate TEXT, ms INTEGER, model TEXT, brain_reply TEXT, brain_unheard INTEGER, "
                 "acted INTEGER, mode TEXT, gated INTEGER)",)
SHADOW_COLUMNS = (("acted", "INTEGER"), ("mode", "TEXT"), ("gated", "INTEGER"))   # added to a file created before they existed
_prepare_lock = threading.Lock()
_prepared: set[str] = set()


def _make_private(path: Path, mode: int) -> None:
    """chmod only when the mode is wider; an error (not ours, read-only) never fails the turn."""
    try:
        if os.stat(path).st_mode & 0o077 & ~mode:
            os.chmod(path, mode)
    except OSError as error:
        LOG.warning("fast_shadow_chmod_failed class=%s", type(error).__name__)


def _is_prepared(db_path: str) -> bool:
    """Prepared in this process and still there with a private mode (the file may have been replaced or widened since)."""
    try:
        return db_path in _prepared and not os.stat(db_path).st_mode & 0o077
    except OSError:
        return False


def _prepare_shadow(db_path: str) -> None:
    """Directory 0700 when created here, file 0600 (an existing wider file is narrowed), schema and column upgrade: once per process and file (again if the file vanished or widened), under a lock
    (two threads must not both ALTER, nor open/close a database another thread holds locked)."""
    path = Path(db_path)
    made = not path.parent.exists()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if made:   # a directory that was already there (a shared state dir, an owner's choice) keeps its mode
        _make_private(path.parent, 0o700)
    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        pass
    _make_private(path, 0o600)
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        for statement in SHADOW_SCHEMA:
            conn.execute(statement)
        have = {row[1] for row in conn.execute("PRAGMA table_info(fast_shadow)")}
        for column, kind in SHADOW_COLUMNS:
            if column not in have:
                try:
                    conn.execute(f"ALTER TABLE fast_shadow ADD COLUMN {column} {kind}")
                except sqlite3.OperationalError as error:
                    if "duplicate column" not in str(error):   # another process upgraded the file first
                        raise
        conn.commit()
    finally:
        conn.close()


def log_shadow(db_path: str, text: str, decision: Decision, model: str, brain_reply: str | None, *, brain_unheard: bool | None,
               acted: bool, mode: str, gated: bool) -> None:
    """One row per shadow decision. Own file (never `dialogs`, `heard`, the brain's history or the dashboard): the candidate text is not
    something the speaker said. `brain_reply` and `brain_unheard` are NULL when the brain never answered (the fast tier acted, the turn
    failed or was cancelled); `acted` says whether the fast tier spoke; `gated` that the code would not have let it act on this turn
    (a follow-up within STICKY_S of a brain answer, or an answer to the brain's question). Directory 0700, file 0600."""
    try:
        with _prepare_lock:
            if not _is_prepared(db_path):
                _prepare_shadow(db_path)
                _prepared.add(db_path)
        conn = sqlite3.connect(db_path, timeout=5)
        try:
            conn.execute("INSERT INTO fast_shadow(ts,turn,text,kind,reason,candidate,ms,model,brain_reply,brain_unheard,acted,mode,gated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (time.time(), jev.turn_hash(text), text, decision.kind, decision.reason, decision.candidate, decision.ms, model,
                          brain_reply, None if brain_unheard is None else int(brain_unheard), int(acted), mode, int(gated)))
            conn.commit()
        finally:
            conn.close()
    except (sqlite3.Error, OSError) as error:
        LOG.warning("fast_shadow_log_failed class=%s", type(error).__name__)


def describe(decision: Decision, turn: str, model: str, mode: str) -> str:
    """`key=value` fields of the fast log line: the class, why, latency, the model and a hash of the turn; never the text."""
    return f"mode={mode} kind={decision.kind} reason={decision.reason} ms={decision.ms} model={model} turn={turn}"


# ── the same call as the post-ASR corrector's model (asr_correct.py speaks the Anthropic request shape) ─────────────────────────

@dataclass(frozen=True)
class Credential:
    secret: str = field(repr=False)   # the key never reaches a repr, a traceback or a log line
    fingerprint: str


class Failover(Exception):
    """What `asr_correct.Corrector` reads: a code and how long the key rests."""

    def __init__(self, code: str, cooldown_seconds: float):
        super().__init__(code)
        self.cooldown_seconds = cooldown_seconds


def corrector_post(session: Any, url: str, effort: str) -> Callable[[Credential, dict[str, Any], float], Awaitable[str]]:
    """`post(credential, anthropic_body, timeout) -> reply text` for `asr_correct.Corrector`: the Anthropic-shaped request it builds
    (system blocks, one user message, `model` from asr.json) becomes one OpenAI-shaped chat completion on the fast provider.
    A non-200 raises `Failover` with a cooldown the corrector understands (the status decides, whatever the body is); a timeout
    propagates as such (not the key's fault)."""
    import aiohttp

    async def post(credential: Credential, body: dict[str, Any], timeout: float) -> str:
        system = "\n".join(block.get("text", "") for block in body.get("system", []) if isinstance(block, dict))
        request = {"model": body["model"], "temperature": 0, "max_completion_tokens": int(body.get("max_tokens", 48)) + (512 if body["model"].startswith("gpt-oss") else 0),
                   "reasoning_effort": effort, "messages": [{"role": "system", "content": system}, *body["messages"]]}
        try:
            async with session.post(url, headers={"Authorization": f"Bearer {credential.secret}", "Content-Type": "application/json"},
                                    json=request, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=timeout)) as response:
                status = response.status
                try:
                    data = await response.json(content_type=None)
                except ValueError:   # an HTML or plain-text error page from an edge: the status below still decides
                    data = None
        except asyncio.TimeoutError:   # aiohttp's ServerTimeoutError is also a ClientError: a slow call is not the key's fault
            raise
        except aiohttp.ClientError:
            raise Failover("transport_unavailable", 30) from None
        if status in (401, 403):
            raise Failover("auth", 3600)
        if status == 429:
            raise Failover("rate_limited", 60)
        content = _parse_content(data) if status == 200 else None
        if content is None:
            raise Failover(f"http_{status}", 30)
        return content

    return post
