"""Home Assistant executors for voice commands the quasar layer cannot parse (AC setpoints and deltas, light colour
and brightness). Entities are resolved through HA areas, so a room never borrows a device from another room: when the
room has no suitable entity the answer says so instead of acting elsewhere.

A command without a room is about the room of the speaker that heard it. That room is read from Home Assistant the way
the quasar overlay's speaker-room layer reads it (overlays/speaker-room): the area of the station's `media_player`
entity, whose id ends in the station id; the adapter keeps no station table of its own. A station whose room Home
Assistant does not tell is asked for the room, never guessed (the living room is no default).

An air conditioner that is off and is asked for a mode, a setpoint, a change of temperature or just «включи» is switched on (the
owner, tg#31285: if it is off, it has to be turned on). The mode, in this order: the one asked for; the way a «теплее»/«холоднее» asks to go; for a setpoint, heat or cool by where
the setpoint sits against the room temperature (when the unit reports it and it is a degree or more away); heat when it is cold outside
(at most `OUTDOOR_HEAT_AT_OR_BELOW_C`) or cool when it is hot (at least `OUTDOOR_COOL_AT_OR_ABOVE_C`) by the outdoor temperature of the home's
`weather.*` entity, when there is one; the one the unit ran last; automatic; the first mode it has. Cool is never a default of its own: it is chosen by the phrase, «холоднее», a setpoint below the room, a hot day outside or the unit's own last mode (the first mode it has comes last and passes over cool). The answer is
spoken from the state read back after the call, never from what was asked: a unit that does not show the command is not reported as switched on.
A unit named by its number («кондиционер два», «второй кондиционер»; `unit` or `nth` of the command) is that unit whatever room the speaker
stands in: the number is the one that ends the unit's name in Home Assistant («Кондей 2», else the `_2` of the entity id). A number no unit
carries, or two units carry, gets the one-line answer of the room question («Назови комнату или номер в команде») and no call: a unit is
never picked for a number it does not have.
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

import home_status
import utterance_trace

AREAS = {
    "living": "Гостиная",
    "kitchen": "Кухня",
    "bedroom": "Спальня",
    "studio": "Студия",
    "hall": "Прихожая",
    "upstairs": "Второй этаж",
}

# Entity registry of the quasar layer and hacli (`entity \t friendly name \t area` per entity that has a device). hacli
# answers this very template from its cache, with status 200, while Home Assistant is down.
REGISTRY_TEMPLATE = (
    "{% for e in states %}{% set d = device_id(e.entity_id) %}"
    "{% if d %}{{ e.entity_id }}\t{{ e.attributes.friendly_name }}\t"
    "{{ area_name(d) }}\n{% endif %}{% endfor %}"
)
OWN_PLAYER_PREFIX = "media_player.aisis_speaker_"   # the AISIS speaker's own player wins over the Yandex integration's one
# Equipment lights (printers' LEDs) that are never part of «свет»: the same filter as the quasar layer's JUNK_LIGHT.
JUNK_LIGHT = re.compile(r"(k1se|snapmaker|cavity)", re.IGNORECASE)

HVAC_MODES = {"heat": "heat", "cool": "cool", "dry": "dry", "fan": "fan_only", "auto": "auto"}
MODE_NAMES = {"heat": "обогрев", "cool": "охлаждение", "dry": "осушение", "fan": "вентиляция", "auto": "авто"}
MODE_VERBS = {"heat": "Включаю обогрев.", "cool": "Включаю охлаждение.", "dry": "Включаю осушение.",
              "fan": "Включаю вентиляцию.", "auto": "Включаю автоматический режим."}
# What a climate entity reports as its state, by the mode keys above, and how a mode is said after «включён».
STATE_MODES = {**{state: key for key, state in HVAC_MODES.items()}, "heat_cool": "auto"}
MODE_STATES = {"heat": "на обогрев", "cool": "на охлаждение", "dry": "на осушение", "fan": "на вентиляцию", "auto": "в автоматическом режиме"}

COLOR_NAMES = {"white": "белый", "red": "красный", "blue": "синий", "green": "зелёный", "yellow": "жёлтый",
               "orange": "оранжевый", "purple": "фиолетовый", "pink": "розовый", "warm": "тёплый", "cold": "холодный"}
KELVIN = {"warm": 2700, "cold": 6500, "white": 4000}
COLOR_MODES = {"hs", "xy", "rgb", "rgbw", "rgbww"}

REPLY_WHICH_ROOM = "В какой комнате? Назови комнату в команде."
REPLY_UNKNOWN_ROOM = "Не знаю такую комнату."
REPLY_UNKNOWN_COMMAND = "Не понял, что сделать."
REPLY_NO_CLIMATE = "В комнате «{area}» нет кондиционера."
REPLY_NO_LIGHT = "В комнате «{area}» нет света."
REPLY_CLIMATE_UNAVAILABLE = "Кондиционер сейчас недоступен."
REPLY_MODE_UNSUPPORTED = "Кондиционер так не умеет."
REPLY_NO_CURRENT_TEMP = "Не знаю, какая сейчас температура на кондиционере."
REPLY_BAD_DELTA = "Не понял, на сколько изменить температуру."
REPLY_NO_SUCH_UNIT = "Кондиционера с таким номером нет. Назови комнату или номер в команде."
REPLY_WHICH_UNIT_ROOM = "Какой именно? Назови комнату вместо номера."
REPLY_AC_OFF = "Кондиционер выключен."
REPLY_AC_ALREADY_OFF = "Кондиционер уже выключен."
REPLY_NO_COLOR = "Эта лампа не меняет цвет."
REPLY_NO_BRIGHTNESS = "Эта лампа не регулируется по яркости."
REPLY_LIGHT_UNAVAILABLE = "Свет сейчас недоступен."
# What is said after a command is decided by what was OBSERVED (ha-cli verifies every call against the device state): the state said
# yes, the state said no, or nothing could be read. A cause (a restart, an outage) is only named when ha-cli observed it.
REPLY_QUEUED = "Home Assistant недоступен, команду выполню, когда он вернётся."
REPLY_QUEUED_STARTING = "Home Assistant запускается, команду выполню, когда он вернётся."
REPLY_QUEUED_UNKNOWN = "Не получилось проверить ответ Home Assistant, команда ждёт в очереди."
REPLY_UNVERIFIED = "Не получилось проверить ответ Home Assistant."
REPLY_NOT_CONFIRMED = "Команду отправил, но не вижу, чтобы устройство её выполнило."
REPLY_DEVICE_UNAVAILABLE = "Home Assistant видит это устройство недоступным."
REPLY_REJECTED = "Home Assistant отклонил команду."
REPLY_FAILED = "Не удалось выполнить команду умного дома."
REPLY_TEMPERATURE = "Ставлю {temp}."
REPLY_MODE_TEMPERATURE = "{mode}, {temp}."
REPLY_WARMER = "Делаю теплее, {temp}."
REPLY_COOLER = "Делаю прохладнее, {temp}."
REPLY_COLOR = "{color} свет."
REPLY_BRIGHTNESS = "Яркость {percent}."
# After a climate command the unit's state is read back: it takes a moment to report (an IR unit is optimistic, a cloud one lags).
CONFIRM_READS = 4
CONFIRM_PAUSE_S = 0.5
# The heating season by the outdoor temperature (degrees Celsius): at or below the first a unit that is switched on without a mode heats, at or above the second it cools.
OUTDOOR_HEAT_AT_OR_BELOW_C = 10.0
OUTDOOR_COOL_AT_OR_ABOVE_C = 25.0

_UNAVAILABLE = ("unavailable", "unknown")


@dataclass(frozen=True)
class HaReply:
    """What a POST to ha-cli answered. `verify` is ha-cli's verdict on the device state after the call (hacli.py, ha_verify.py):
    {"result": ok|failed|unknown|skipped, "reason", "ms", "attempts", "after": {entity: state}}; None from a proxy that does not
    verify. `ha`: Home Assistant's own outcome as ha-cli saw it (an HTTP status or an error kind), `down`: the evidence that
    Home Assistant is gone, on a call that was queued."""
    status: int
    body: Any = None
    verify: dict | None = None
    action: str | None = None
    ha: str | None = None
    down: str | None = None

    @classmethod
    def from_response(cls, status: int, body: Any, headers: Any) -> "HaReply":
        result = headers.get("X-Aisis-Verify")
        verify = None
        if result:
            after = {}
            for item in (headers.get("X-Aisis-Verified-State") or "").split(","):
                entity, _, state = item.partition("=")
                if entity and state:
                    after[entity] = state
            ms, attempts = headers.get("X-Aisis-Verify-Ms"), headers.get("X-Aisis-Verify-Attempts")
            verify = {"result": result, "reason": headers.get("X-Aisis-Verify-Reason"),
                      "ms": int(ms) if ms and ms.isdigit() else None, "attempts": int(attempts) if attempts and attempts.isdigit() else None,
                      "after": after or None}
            unchecked = [part for part in (headers.get("X-Aisis-Verify-Unchecked") or "").split(",") if part]
            if unchecked:
                verify["unchecked"] = unchecked
        return cls(status, body, verify, headers.get("X-Aisis-Action"), headers.get("X-Aisis-Ha-Status"), headers.get("X-Aisis-Down"))


class _Outcome(Exception):
    """Abort a command with the sentence to speak (no such device, Home Assistant failed) and the reason code of that sentence."""

    def __init__(self, reply: str, why: str = "not_executed") -> None:
        super().__init__(reply)
        self.reply = reply
        self.why = why


def _plural(n: int, forms: tuple[str, str, str]) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return forms[0]
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return forms[1]
    return forms[2]


def _number(value: float) -> str:
    if float(value).is_integer():
        return str(int(value))
    return str(round(float(value), 1)).replace(".", ",")


def _degrees(value: float) -> str:
    if float(value).is_integer():
        return f"{int(value)} {_plural(int(value), ('градус', 'градуса', 'градусов'))}"
    return f"{_number(value)} градуса"


def _num(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _unit_number(args: dict) -> int | None:
    """The number of the air conditioner a command names («кондиционер два»: `unit`, «второй кондиционер»: `nth`); None when it names none."""
    raw = args.get("unit") or args.get("nth")
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def _parse_time(value: Any) -> datetime | None:
    """An ISO timestamp of a state (`last_changed`) as an aware datetime; None for anything unreadable or without a zone."""
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


class _Command:
    """The service calls of one voice command. hacli answers 202 when it OBSERVED Home Assistant gone and queued the call for the
    recovery: the command goes on, so that every operation of it (all the entities, the mode and the setpoint) is queued.
    `queued` is None, or the evidence of the outage hacli gave (empty from a proxy that gave none)."""

    def __init__(self) -> None:
        self.queued: str | None = None
        self.verified = 0           # calls whose device state was read and was as expected
        self.partial = 0            # calls whose state matched but part of the request (a colour the lamp cannot show) could not be checked
        self.unverified = 0         # calls Home Assistant acknowledged without a verdict
        self.failure: _Outcome | None = None   # the first independent call that was not confirmed: spoken once the others were sent

    def raise_failure(self) -> None:
        if self.failure is not None:
            raise self.failure


class _Plan:
    """One unit of a climate command: whether it was off, and what was sent to it (`mode`, `temp`; `sent` False: nothing, it already runs)."""

    def __init__(self, entity: dict, was_off: bool, mode: str | None, temp: float | None, sent: bool = True) -> None:
        self.entity, self.was_off, self.mode, self.temp, self.sent = entity, was_off, mode, temp, sent


def _registry(body: Any) -> dict[str, str]:
    """entity id -> area name from the tab-separated registry (`REGISTRY_TEMPLATE`); entities without an area are left out."""
    if not isinstance(body, str):
        return {}
    areas: dict[str, str] = {}
    for line in body.splitlines():
        entity_id, _, rest = line.partition("\t")
        area = rest.rpartition("\t")[2].strip()
        if entity_id and area and area != "None":
            areas[entity_id] = area
    return areas


def speaker_area(areas: dict[str, str], station: str | None) -> str | None:
    """The HA area of the station `station` (speaker-room.ts `speakerArea`): the area of its own player entity, else of any
    player whose id ends in `_<station id>`; None when Home Assistant has no such player or it has no area."""
    ident = (station or "").strip().lower()
    if not ident:
        return None
    other: str | None = None
    for entity_id, area in areas.items():
        if not entity_id.startswith("media_player.") or not entity_id.endswith("_" + ident):
            continue
        if entity_id.startswith(OWN_PLAYER_PREFIX):
            return area
        other = other or area
    return other


class HaActions:
    def __init__(self, get_json: Callable[[str], Awaitable[Any]],
                 post_json: Callable[[str, dict], Awaitable[HaReply]],
                 ttl: float = 60.0, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 wall: Callable[[], datetime] = lambda: datetime.now(timezone.utc).astimezone(),
                 pick: Callable[[list[str]], str] = random.choice) -> None:
        self._wall = wall
        self._pick = pick
        self._get = get_json
        self._post = post_json
        self._ttl = ttl
        self._clock = clock
        self._sleep = sleep
        self._states: tuple[float, dict[str, dict]] | None = None
        self._areas: dict[str, tuple[float, list[str]]] = {}
        self._registry: tuple[float, dict[str, str]] | None = None
        self._climate_turn = asyncio.Lock()      # one climate command at a time: a «теплее» reads, sends and confirms before the next reads

    @staticmethod
    def _queued_reply(evidence: str) -> str:
        return {"": REPLY_QUEUED_UNKNOWN, "starting": REPLY_QUEUED_STARTING}.get(evidence, REPLY_QUEUED)

    async def run(self, executor: str, args: dict, station: str | None = None) -> str:
        """`station`: the speaker that heard the command, for a command that names no room."""
        if executor == "ha.climate_status":
            return await self._climate_status(args)
        handler = {
            "ha.climate": self._climate,
            "ha.climate_delta": self._climate_delta,
            "ha.climate_off": self._climate_off,
            "ha.light_color": self._light_color,
            "ha.light_brightness": self._light_brightness,
        }.get(executor)
        if handler is None:
            return REPLY_UNKNOWN_COMMAND
        command = _Command()
        try:
            unit = _unit_number(args) if executor.startswith("ha.climate") else None
            if unit is not None:
                args = {**args, "unit": unit, "nth": None}
            area = None if unit is not None else await self._room(args.get("room"), station)
            utterance_trace.note(room=area, unit=unit)
            if executor.startswith("ha.climate"):
                async with self._climate_turn:
                    reply = await handler(area, args, command)
            else:
                reply = await handler(area, args, command)
        except _Outcome as out:
            utterance_trace.note(outcome=out.reply, reply_why=out.why)
            if command.queued is not None:
                # Other calls of the command were queued for Home Assistant's return: the failure is not the whole story.
                return f"{out.reply} {self._queued_reply(command.queued)}"
            return out.reply
        except Exception as err:
            utterance_trace.error("ha: " + type(err).__name__)
            utterance_trace.note(reply_why="ha_exception")
            return REPLY_FAILED
        if command.queued is not None:
            utterance_trace.note(reply_why="ha_down_observed" if command.queued else "ha_queued_unverified")
            return self._queued_reply(command.queued)
        if not command.verified and not command.partial and not command.unverified:
            utterance_trace.note(reply_why="not_executed")     # a reply that needed no Home Assistant call at all
        elif command.partial:
            utterance_trace.note(reply_why="ha_partially_verified")
        else:
            utterance_trace.note(reply_why="ha_verified" if command.verified and not command.unverified else "ha_acknowledged")
        return reply

    async def _room(self, room: str | None, station: str | None) -> str:
        """The HA area the command is about: the room said, else the room of the speaker that heard it."""
        if room:
            area = AREAS.get(room)
            if area is None:
                raise _Outcome(REPLY_UNKNOWN_ROOM)
            return area
        area = speaker_area(await self._area_registry(), station)
        if area is None:
            raise _Outcome(REPLY_WHICH_ROOM)
        return area

    # -- read-only state answers (spec 150): nothing here ever calls a service ----------------------------------------

    async def _climate_status(self, args: dict) -> str:
        """Which air conditioners are on, in what mode, since when, from the states ha-cli holds (read fresh from it: the adapter's own
        cache could be a minute old). A room named in the phrase narrows it; no room is every unit of the home."""
        try:
            return await self._climate_status_text(args)
        except Exception as err:   # Home Assistant or ha-cli did not answer, or answered something unreadable
            utterance_trace.error("ha status: " + type(err).__name__)
            utterance_trace.note(reply_why="ha_status_unavailable")
            return home_status.STATUS_UNAVAILABLE

    async def _climate_status_text(self, args: dict) -> str:
        room = args.get("room")
        area = AREAS.get(room) if room else None
        if room and area is None:
            return REPLY_UNKNOWN_ROOM
        states = await self._all_states(fresh=True)
        areas = await self._area_registry()
        units = []
        for entity_id, entity in sorted(states.items()):
            if not entity_id.startswith("climate."):
                continue
            entity_area = areas.get(entity_id)
            if area is not None and entity_area != area:
                continue
            attrs = entity.get("attributes") or {}
            units.append((entity_area, home_status.Unit(
                where=home_status.locative(entity_area) if entity_area else None,
                state=entity["state"] if isinstance(entity.get("state"), str) else "unknown",   # an entity without a state was not read: never «включён»
                setpoint=_num(attrs.get("temperature")), current=_num(attrs.get("current_temperature")),
                since=_parse_time(entity.get("last_changed")))))
        utterance_trace.note(status_units=len(units), room=area)
        if not units and area is not None:
            return home_status.NO_UNIT_IN_AREA.format(area=area)
        units.sort(key=lambda item: (item[0] is None, item[0] or ""))   # a unit with no known room last
        return home_status.climate_text([unit for _, unit in units], self._wall(), aspect=args.get("aspect"), pick=self._pick)

    async def rooms_with(self, domain: str) -> tuple[str, ...]:
        """The areas that have at least one entity of the domain (`light`, `climate`), in the home's own order; entities that are
        printers' equipment are not «свет». Raises when Home Assistant or ha-cli does not answer."""
        states = await self._all_states()
        areas = await self._area_registry()
        found = {areas[entity_id] for entity_id, entity in states.items()
                 if entity_id.startswith(domain + ".") and entity_id in areas and entity.get("state") not in _UNAVAILABLE
                 and not (domain == "light" and JUNK_LIGHT.search(entity_id))}
        order = list(AREAS.values())
        return tuple(sorted(found, key=lambda name: (order.index(name) if name in order else len(order), name)))

    # -- lookup ---------------------------------------------------------------------------------------------------

    async def _all_states(self, fresh: bool = False) -> dict[str, dict]:
        now = self._clock()
        if not fresh and self._states and now - self._states[0] < self._ttl:
            return self._states[1]
        raw = await self._get("/api/states")
        if not isinstance(raw, list):
            raise _Outcome(REPLY_FAILED, "ha_read_failed")
        states = {s["entity_id"]: s for s in raw if isinstance(s, dict) and isinstance(s.get("entity_id"), str)}
        self._states = (now, states)
        return states

    async def _area_registry(self) -> dict[str, str]:
        now = self._clock()
        if self._registry and now - self._registry[0] < self._ttl:
            return self._registry[1]
        reply = await self._post("/api/template", {"template": REGISTRY_TEMPLATE})
        if reply.status != 200:
            raise _Outcome(REPLY_FAILED, "ha_read_failed")
        areas = _registry(reply.body)
        self._registry = (now, areas)
        return areas

    async def _area_entity_ids(self, area: str) -> list[str]:
        now = self._clock()
        cached = self._areas.get(area)
        if cached and now - cached[0] < self._ttl:
            return cached[1]
        # The area name is data (Home Assistant's, or the station's registry entry): it reaches the template only as an escaped
        # string literal. json.dumps escapes the double quote, the backslash and control characters, which Jinja's string
        # tokenizer decodes back; an apostrophe or `') if … else area_entities('` in a name stays inside the string.
        template = f"{{{{ area_entities({json.dumps(area, ensure_ascii=False)}) | tojson }}}}"
        reply = await self._post("/api/template", {"template": template})
        if reply.status != 200:
            raise _Outcome(REPLY_FAILED, "ha_read_failed")
        body = reply.body
        try:
            parsed = json.loads(body) if isinstance(body, str) else body
        except ValueError:
            # hacli answers every template with its cached registry while Home Assistant is down: read the area off that
            registry = _registry(body)
            parsed = [entity_id for entity_id, name in registry.items() if name == area] if registry else None
        if not isinstance(parsed, list):
            raise _Outcome(REPLY_FAILED, "ha_read_failed")
        ids = [e for e in parsed if isinstance(e, str)]
        self._areas[area] = (now, ids)
        return ids

    async def _in_area(self, area: str, domain: str) -> list[dict]:
        ids = await self._area_entity_ids(area)
        states = await self._all_states()
        return [states[i] for i in ids if i.startswith(domain + ".") and i in states]

    async def _service(self, command: _Command, domain: str, service: str, body: dict) -> None:
        started = time.monotonic()
        fields = {"service": f"{domain}.{service}", "entity": body.get("entity_id"),
                  "data": {k: v for k, v in body.items() if k != "entity_id"} or None}
        try:
            reply = await self._post(f"/api/services/{domain}/{service}", body)
        except Exception as err:
            utterance_trace.call("ha", **fields, ok=False, error=type(err).__name__, ms=int((time.monotonic() - started) * 1000))
            raise _Outcome(REPLY_UNVERIFIED, "ha_unreachable")
        verify = reply.verify or {}
        result = verify.get("result")
        ok = reply.status == 202 or result == "ok" or (result not in ("failed", "unknown") and 200 <= reply.status < 300)
        utterance_trace.call("ha", **fields, status=reply.status, ok=ok, queued=True if reply.status == 202 else None,
                             verify=reply.verify, aid=reply.action, ha=reply.ha, down=reply.down,
                             ms=int((time.monotonic() - started) * 1000))
        if reply.status == 202:
            command.queued = reply.down or ""
        elif result == "ok":
            if verify.get("unchecked"):
                command.partial += 1
            else:
                command.verified += 1
        elif result == "failed":
            unavailable = verify.get("reason") == "device_unavailable"
            raise _Outcome(REPLY_DEVICE_UNAVAILABLE if unavailable else REPLY_NOT_CONFIRMED,
                           "ha_device_unavailable" if unavailable else "ha_not_confirmed")
        elif result == "unknown":
            raise _Outcome(REPLY_UNVERIFIED, "ha_unverified")
        elif 400 <= reply.status < 500:
            raise _Outcome(REPLY_REJECTED, "ha_rejected")
        elif 200 <= reply.status < 300:
            command.unverified += 1
        else:
            raise _Outcome(REPLY_FAILED, "ha_error")

    async def _each(self, command: _Command, call: Awaitable[Any]) -> tuple[bool, Any]:
        """One of several calls that do not depend on each other (the lamps of a room, the units of an area): a call that was not
        confirmed does not stop the others, the first such failure is spoken after all of them were sent. An unreachable ha-cli
        still stops the command: every further call would wait for the same timeout."""
        try:
            return True, await call
        except _Outcome as outcome:
            if outcome.why == "ha_unreachable":
                raise
            command.failure = command.failure or outcome
            return False, None

    # -- climate --------------------------------------------------------------------------------------------------

    async def _climates(self, area: str) -> list[dict]:
        found = await self._in_area(area, "climate")
        if not found:
            raise _Outcome(REPLY_NO_CLIMATE.format(area=area))
        live = [c for c in [await self._fresh(c) for c in found] if c.get("state") not in _UNAVAILABLE]
        if not live:
            raise _Outcome(REPLY_CLIMATE_UNAVAILABLE)
        return live

    async def _fresh(self, entity: dict) -> dict:
        """The entity as Home Assistant reports it now. The list of states is cached for `ttl`: a unit switched off a moment ago by hand must
        not be taken for running. The cached dict is updated in place, so the next command starts from what was read. A read that fails
        marks the entity `_unread` (its state is a guess). While Home Assistant is down hacli serves its old cache with `_stale` set: that
        is no reading either, and the entity keeps the setpoint of the command still waiting in the queue (a second «теплее» adds to it)."""
        try:
            seen = await self._get("/api/states/" + entity["entity_id"])
        except Exception:
            entity["_unread"] = True
            return entity
        if isinstance(seen, dict) and seen.get("_stale"):
            entity["_unread"] = True
            return entity
        if isinstance(seen, dict) and seen.get("entity_id") == entity["entity_id"]:
            entity.clear()
            entity.update(seen)
        return entity

    @staticmethod
    def _is_off(entity: dict) -> bool:
        """Off, or not known to run: a state that could not be read is not proof that the unit runs."""
        return entity.get("state") == "off" or "_unread" in entity

    @staticmethod
    def _clamp(entity: dict, temp: float) -> float:
        attrs = entity.get("attributes") or {}
        low, high = _num(attrs.get("min_temp")), _num(attrs.get("max_temp"))
        if low is not None:
            temp = max(temp, low)
        if high is not None:
            temp = min(temp, high)
        return temp

    @staticmethod
    def _wake_mode(entity: dict, temp: float | None, outdoor: float | None, direction: int | None = None) -> str | None:
        """The mode to switch an `off` unit to when the command names none (the module docstring has the order): heat or cool by where the
        setpoint sits against the room temperature (when it is known and a degree or more away), else the way a «теплее»/«холоднее» asks
        to go, else heat in the cold and cool in the heat outside, else the mode the unit reports it ran last, else automatic, else the
        first it has. A mode the unit does not have is skipped."""
        attrs = entity.get("attributes") or {}
        modes = [m for m in attrs.get("hvac_modes") or [] if isinstance(m, str) and m != "off"]
        if not modes:
            return None
        current = _num(attrs.get("current_temperature"))
        if direction is not None:
            asked = "heat" if direction > 0 else "cool"
            if asked in modes:
                return asked
        if temp is not None and current is not None and abs(temp - current) >= 1:
            preferred = "heat" if temp > current else "cool"
            if preferred in modes:
                return preferred
        if outdoor is not None:
            season = "heat" if outdoor <= OUTDOOR_HEAT_AT_OR_BELOW_C else "cool" if outdoor >= OUTDOOR_COOL_AT_OR_ABOVE_C else None
            if season in modes:
                return season
        last = attrs.get("last_hvac_mode")
        if last in modes:
            return last
        for mode in ("auto", "heat_cool"):
            if mode in modes:
                return mode
        return next((m for m in modes if m != "cool"), modes[0])

    async def _outdoor(self) -> float | None:
        """The outdoor temperature in degrees Celsius from the home's own `weather.*` entity (one whose id starts with
        `weather.forecast_home` is preferred), else the first usable one, read from the cached states;
        None when there is none, it is unavailable, reports another unit or no temperature."""
        try:
            states = await self._all_states()
        except Exception:  # an optional read: a failed refetch must not fail the command
            return None
        ordered = sorted(states, key=lambda entity_id: not entity_id.startswith("weather.forecast_home"))
        for entity_id in ordered:
            if not entity_id.startswith("weather.") or states[entity_id].get("state") in _UNAVAILABLE:
                continue
            attrs = states[entity_id].get("attributes") or {}
            value = _num(attrs.get("temperature"))
            if value is not None and attrs.get("temperature_unit", "°C") == "°C":
                return value
        return None

    async def _numbered_units(self) -> dict[int, list[dict]]:
        """The climate entities by their number: the one that ends the name the owner sees («Кондей 2»), else the `_2` that ends the entity id."""
        found: dict[int, list[dict]] = {}
        for entity_id, entity in (await self._all_states()).items():
            if not entity_id.startswith("climate."):
                continue
            name = str((entity.get("attributes") or {}).get("friendly_name") or "")
            tail = re.search(r"(\d+)\s*$", name) or re.search(r"_(\d+)$", entity_id)
            if tail:
                found.setdefault(int(tail.group(1)), []).append(entity)
        return found

    async def _unit_climate(self, unit: int) -> dict:
        """The one unit that carries the number, as Home Assistant reports it now. No unit, or more than one: the question, never a guess."""
        found = (await self._numbered_units()).get(unit, [])
        if len(found) > 1:
            # A registry entry no integration provides any more stays as `unavailable`: it does not make the number ambiguous.
            found = [entity for entity in found if entity.get("state") not in _UNAVAILABLE] or found
        if len(found) > 1:
            raise _Outcome(REPLY_WHICH_UNIT_ROOM)
        if not found:
            raise _Outcome(REPLY_NO_SUCH_UNIT)
        entity = await self._fresh(found[0])
        if entity.get("state") in _UNAVAILABLE:
            raise _Outcome(REPLY_CLIMATE_UNAVAILABLE)
        return entity

    @staticmethod
    def _shows(entity: dict, mode: str | None, temp: float | None) -> bool:
        """Whether the unit reports what the command asked for: the mode (a running unit when none was asked) and, when a setpoint was
        asked, that setpoint (a unit that reports none, as in dry or fan mode, confirms nothing)."""
        state = entity.get("state")
        if mode is not None and state != mode:
            return False
        if mode is None and (state == "off" or state in _UNAVAILABLE):
            return False
        got = _num((entity.get("attributes") or {}).get("temperature"))
        return temp is None or (got is not None and abs(got - temp) < 0.3)      # an unreported setpoint confirms no setpoint

    async def _confirm(self, entity_id: str, mode: str | None, temp: float | None) -> dict:
        """The unit once it shows the command, read back a few times; the answer to speak (as an _Outcome) when it never does or cannot be read."""
        seen = None
        for attempt in range(CONFIRM_READS):
            if attempt:
                await self._sleep(CONFIRM_PAUSE_S)
            try:
                got = await self._get("/api/states/" + entity_id)
            except Exception:
                break      # an unreadable Home Assistant is not asked four times in a voice turn
            if isinstance(got, dict) and got.get("_stale"):
                break      # hacli's old cache is not what the unit reports
            if isinstance(got, dict):
                seen = got
                if self._shows(got, mode, temp):
                    utterance_trace.call("ha", service="climate.read_back", entity=entity_id, ok=True, attempts=attempt + 1, state=got.get("state"))
                    return got
        utterance_trace.call("ha", service="climate.read_back", entity=entity_id, ok=False, attempts=CONFIRM_READS,
                             state=None if seen is None else seen.get("state"))
        if seen is None:
            raise _Outcome(REPLY_UNVERIFIED, "ha_unverified")
        if seen.get("state") in _UNAVAILABLE:
            raise _Outcome(REPLY_CLIMATE_UNAVAILABLE, "ha_device_unavailable")
        raise _Outcome(REPLY_NOT_CONFIRMED, "ha_not_confirmed")

    async def _settle(self, command: _Command, plans: list["_Plan"]) -> list[dict]:
        """What each unit reports after the command. Nothing is read for a queued command (Home Assistant is down) or for a unit that got none."""
        if command.queued is not None:
            return []
        return [await self._confirm(p.entity["entity_id"], p.mode, p.temp) if p.sent else p.entity for p in plans]

    @staticmethod
    def _observed(entity: dict) -> tuple[str | None, float | None]:
        return STATE_MODES.get(entity.get("state")), _num((entity.get("attributes") or {}).get("temperature"))

    def _reply_switched_on(self, entity: dict) -> str:
        key, temp = self._observed(entity)
        head = "Кондиционер включён" + (" " + MODE_STATES[key] if key else "")
        return head + (", " + _degrees(temp) if temp is not None else "") + "."

    def _reply_already_on(self, entity: dict) -> str:
        key, temp = self._observed(entity)
        detail = [MODE_NAMES[key]] if key else []
        if temp is not None:
            detail.append(_degrees(temp))
        return "Кондиционер уже включён" + (": " + ", ".join(detail) if detail else "") + "."

    async def _set_temperature(self, command: _Command, entity: dict, temp: float, force_mode: str | None = None,
                              outdoor: float | None = None, direction: int | None = None) -> tuple[float, str | None]:
        """Set the setpoint of one unit, starting it first when it is off. Returns the setpoint sent and the mode sent (None: kept)."""
        entity_id = entity["entity_id"]
        temp = self._clamp(entity, temp)
        mode = force_mode
        if mode is None and self._is_off(entity):
            mode = self._wake_mode(entity, temp, outdoor, direction)
        if mode is not None:
            await self._service(command, "climate", "set_hvac_mode", {"entity_id": entity_id, "hvac_mode": mode})
            entity["state"] = mode
        await self._service(command, "climate", "set_temperature",
                            {"entity_id": entity_id, "temperature": int(temp) if temp.is_integer() else temp})
        # States are cached for `ttl`; a repeated «теплее» inside it must start from the setpoint just sent.
        entity.setdefault("attributes", {})["temperature"] = temp
        return temp, mode

    async def _climate(self, area: str | None, args: dict, command: _Command) -> str:
        mode_key = args.get("mode")
        temperature = _num(args.get("temperature"))
        if mode_key is not None and mode_key not in HVAC_MODES:
            return REPLY_UNKNOWN_COMMAND
        unit = args.get("unit")
        entities = [await self._unit_climate(unit)] if unit is not None else await self._climates(area)
        outdoor = await self._outdoor()
        hvac = HVAC_MODES.get(mode_key) if mode_key else None
        if hvac is not None:
            supported = [e for e in entities if not (e.get("attributes") or {}).get("hvac_modes")
                         or hvac in e["attributes"]["hvac_modes"]]
            if not supported:
                return REPLY_MODE_UNSUPPORTED
            entities = supported
        plans: list[_Plan] = []
        for entity in entities:
            was_off = self._is_off(entity)
            if temperature is None and hvac is None:
                # «включи кондиционер»: the grammar gives neither mode nor setpoint only for an on-verb. A unit that runs is left alone.
                mode = self._wake_mode(entity, None, outdoor) if was_off else None
                if was_off and mode is None:
                    return REPLY_MODE_UNSUPPORTED
                if mode is None:
                    plans.append(_Plan(entity, was_off, None, None, sent=False))
                else:
                    sent, _ = await self._each(command, self._service(command, "climate", "set_hvac_mode",
                                                                      {"entity_id": entity["entity_id"], "hvac_mode": mode}))
                    if sent:
                        plans.append(_Plan(entity, was_off, mode, None))
            elif temperature is None:
                sent, _ = await self._each(command, self._service(command, "climate", "set_hvac_mode",
                                                                  {"entity_id": entity["entity_id"], "hvac_mode": hvac}))
                if sent:
                    entity["state"] = hvac
                    plans.append(_Plan(entity, was_off, hvac, None))
            else:
                sent, result = await self._each(command, self._set_temperature(command, entity, temperature, hvac, outdoor=outdoor))
                if sent:
                    plans.append(_Plan(entity, was_off, result[1], result[0]))
        command.raise_failure()
        seen = await self._settle(command, plans)
        if command.queued is not None:
            return REPLY_QUEUED
        if not any(p.sent for p in plans):
            return self._reply_already_on(seen[0])
        woken = [state for p, state in zip(plans, seen) if p.was_off]
        if woken:
            return self._reply_switched_on(woken[0])
        if temperature is None:
            return MODE_VERBS[mode_key]
        spoken = plans[0].temp
        if mode_key is None:
            return REPLY_TEMPERATURE.format(temp=_degrees(spoken))
        return REPLY_MODE_TEMPERATURE.format(mode=MODE_NAMES[mode_key].capitalize(), temp=_degrees(spoken))

    async def _climate_off(self, area: str | None, args: dict, command: _Command) -> str:
        """Turn off the air conditioner a command names by its number. A unit that is off gets no call; one whose state could not be read does."""
        entity = await self._unit_climate(args.get("unit"))
        if entity.get("state") == "off" and "_unread" not in entity:
            return REPLY_AC_ALREADY_OFF
        await self._service(command, "climate", "set_hvac_mode", {"entity_id": entity["entity_id"], "hvac_mode": "off"})
        await self._settle(command, [_Plan(entity, False, "off", None)])
        if command.queued is not None:
            return REPLY_QUEUED
        return REPLY_AC_OFF

    async def _climate_delta(self, area: str, args: dict, command: _Command) -> str:
        direction = args.get("direction")
        if direction not in (1, -1):
            return REPLY_UNKNOWN_COMMAND
        delta = args.get("delta")
        amount = 1.0
        if delta:
            unit = str(delta.get("unit") or "")
            amount_value = _num(delta.get("amount"))
            if amount_value is None or amount_value <= 0 or not (unit == "" or unit.startswith("градус")):
                return REPLY_BAD_DELTA
            amount = amount_value
        entities = await self._climates(area)
        outdoor = await self._outdoor()
        plans: list[_Plan] = []
        for entity in entities:
            attrs = entity.get("attributes") or {}
            base = _num(attrs.get("temperature"))
            if base is None:
                base = _num(attrs.get("current_temperature"))
            if base is None:
                if len(entities) == 1:
                    return REPLY_NO_CURRENT_TEMP
                continue
            was_off = self._is_off(entity)
            sent, result = await self._each(command, self._set_temperature(command, entity, base + direction * amount,
                                                                           outdoor=outdoor, direction=direction))
            if sent:
                plans.append(_Plan(entity, was_off, result[1], result[0]))
        command.raise_failure()
        if not plans:
            return REPLY_NO_CURRENT_TEMP
        seen = await self._settle(command, plans)
        if command.queued is not None:
            return REPLY_QUEUED
        woken = [state for p, state in zip(plans, seen) if p.was_off]
        if woken:
            return self._reply_switched_on(woken[0])
        template = REPLY_WARMER if direction > 0 else REPLY_COOLER
        return template.format(temp=_degrees(plans[0].temp))

    # -- light ----------------------------------------------------------------------------------------------------

    async def _lights(self, area: str) -> list[dict]:
        found = [light for light in await self._in_area(area, "light") if not JUNK_LIGHT.search(light["entity_id"])]
        if not found:
            raise _Outcome(REPLY_NO_LIGHT.format(area=area))
        live = [light for light in found if light.get("state") not in _UNAVAILABLE]
        if not live:
            raise _Outcome(REPLY_LIGHT_UNAVAILABLE)
        return live

    async def _light_color(self, area: str, args: dict, command: _Command) -> str:
        color = args.get("color")
        if color not in COLOR_NAMES:
            return REPLY_UNKNOWN_COMMAND
        done = 0
        for light in await self._lights(area):
            modes = set((light.get("attributes") or {}).get("supported_color_modes") or [])
            has_color = bool(modes & COLOR_MODES)
            has_temp = "color_temp" in modes
            if color in KELVIN and has_temp:
                body: dict[str, Any] = {"color_temp_kelvin": KELVIN[color]}
            elif color == "white" and has_color:
                body = {"color_name": "white"}
            elif color in KELVIN and has_color:
                body = {"color_temp_kelvin": KELVIN[color]}
            elif color not in KELVIN and has_color:
                body = {"color_name": color}
            else:
                continue
            await self._each(command, self._service(command, "light", "turn_on", {"entity_id": light["entity_id"], **body}))
            done += 1
        command.raise_failure()
        if not done:
            return REPLY_NO_COLOR
        return REPLY_COLOR.format(color=COLOR_NAMES[color].capitalize())

    async def _light_brightness(self, area: str, args: dict, command: _Command) -> str:
        percent = _num(args.get("percent"))
        if percent is None or not 1 <= percent <= 100:
            return REPLY_UNKNOWN_COMMAND
        percent = int(percent)
        done = 0
        for light in await self._lights(area):
            modes = (light.get("attributes") or {}).get("supported_color_modes")
            if modes is not None and set(modes) <= {"onoff"}:
                continue
            await self._each(command, self._service(command, "light", "turn_on",
                                                    {"entity_id": light["entity_id"], "brightness_pct": percent}))
            done += 1
        command.raise_failure()
        if not done:
            return REPLY_NO_BRIGHTNESS
        return REPLY_BRIGHTNESS.format(percent=f"{percent} {_plural(percent, ('процент', 'процента', 'процентов'))}")

    async def undimmable_lights(self, args: dict, station: str | None) -> tuple[str, tuple[str, ...]] | None:
        """Read-only (no service call): the area a «включи свет на N процентов» is about and the names of its lights when NONE of them can
        be dimmed (a plug that only switches on and off), else None: the room is unknown, has no light, or one of its lights has brightness
        (a light whose modes Home Assistant does not report counts as able). Used before the quasar layer asks about a percent."""
        percent = _num(args.get("percent"))
        if percent is None or not 1 <= percent < 100:
            return None
        try:
            area = await self._room(args.get("room"), station)
            lights = await self._lights(area)
        except _Outcome:
            return None
        for light in lights:
            modes = (light.get("attributes") or {}).get("supported_color_modes")
            if modes is None or not set(modes) <= {"onoff"}:
                return None
        return area, tuple(str((light.get("attributes") or {}).get("friendly_name") or light["entity_id"]) for light in lights)
