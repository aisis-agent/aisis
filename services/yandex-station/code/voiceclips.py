"""Always-on local archive of every utterance the STT gateway cut from the mic stream.

Each clip is a 16 kHz mono Opus file under <root>/YYYY-MM-DD/<id>.opus (WAV when no ffmpeg
is available) plus one `voice_clips` row in the dialogs DB with the transcript, the level
diagnostics and what became of it (sent to the recognizer, or discarded before it). The
audio never leaves this machine; files are 0600, pruned after the retention window.

Dialog linkage is by time: the gateway does not know the dialog id, so `link_dialogs`
back-fills `dialog_id` from the `dialogs` time window.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import time
import wave
from pathlib import Path

LOG = logging.getLogger("aisis.voiceclips")

CLIP_ID = re.compile(r"^[0-9]{8}T[0-9]{6}-[0-9a-f]{6}$")
DEFAULT_RETENTION_DAYS = 180
ENCODE_TIMEOUT = 20

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS voice_clips("
    "id TEXT PRIMARY KEY, ts REAL NOT NULL, dialog_id TEXT, path TEXT NOT NULL, dur REAL, rate INTEGER, bytes INTEGER, "
    "rms INTEGER, peak INTEGER, voiced_ms INTEGER, floor_rms INTEGER, contrast REAL, "
    "engine TEXT, trigger TEXT, status TEXT NOT NULL, reason TEXT, transcript TEXT, asr_ms INTEGER, "
    "silence_ms INTEGER, final_ms INTEGER, station TEXT)",
    "CREATE INDEX IF NOT EXISTS voice_clips_ts ON voice_clips(ts)",
    "CREATE INDEX IF NOT EXISTS voice_clips_dialog ON voice_clips(dialog_id)",
    # Processed copies of an archived clip (e.g. the enhanced "studio" voice). A sibling table, not rows of voice_clips:
    # the clip feed, truth set and ASR bench enumerate voice_clips and must keep seeing one row per utterance.
    "CREATE TABLE IF NOT EXISTS voice_clip_variants(clip_id TEXT NOT NULL, variant TEXT NOT NULL, path TEXT NOT NULL, "
    "bytes INTEGER, ts REAL NOT NULL, engine TEXT, ms INTEGER, PRIMARY KEY(clip_id, variant))",
    # What a second recogniser (second_opinion.py) thought of a clip: its NBest as JSON. Also a sibling table, for the same reason.
    "CREATE TABLE IF NOT EXISTS clip_hypotheses(clip_id TEXT PRIMARY KEY, ts REAL NOT NULL, source TEXT NOT NULL, primary_text TEXT, "
    "nbest TEXT NOT NULL, ms INTEGER)",
)
COLUMNS = ("id", "ts", "dialog_id", "path", "dur", "rate", "bytes", "rms", "peak", "voiced_ms", "floor_rms", "contrast",
           "engine", "trigger", "status", "reason", "transcript", "asr_ms", "silence_ms", "final_ms", "station")
# Clips of commands recognised by the commands spotter (spotter_clips.py): `trigger` and `engine` mark them, because their
# transcript is the spotter's, not Whisper's, and must not count in the recognizer-quality numbers.
SPOTTER_TRIGGER = "spotter"
SPOTTER_ENGINE = "споттер команд"
_LEGACY_SPOTTER_ENGINE = "колонка сама (споттер команд)"   # what archives made before the neutral wording hold; renamed on first connect
_ENGINE_RENAMED: set[str] = set()
# A segment that was only the activation word (wake_word.py): an event of the session, not an utterance. Its row is kept (audio,
# what Whisper wrote in `transcript`, `reason='wake'`) but it is no request: the clip feed never posts it alone, the ASR bench skips it.
ACTIVATION = "activation"


def root() -> Path:
    return Path(os.environ.get("AISIS_VOICE_ARCHIVE") or os.path.expanduser("~/.local/share/aisis/voice-archive"))


def retention_days() -> int:
    try:
        return max(1, int(os.environ.get("AISIS_VOICE_RETENTION_DAYS", DEFAULT_RETENTION_DAYS)))
    except ValueError:
        return DEFAULT_RETENTION_DAYS


def connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    for statement in SCHEMA:
        conn.execute(statement)
    if "station" not in {row[1] for row in conn.execute("PRAGMA table_info(voice_clips)")}:  # archives made before the column
        try:
            conn.execute("ALTER TABLE voice_clips ADD COLUMN station TEXT")
        except sqlite3.OperationalError:  # another process migrated first
            pass
    if db_path not in _ENGINE_RENAMED:   # once per process and archive: the label is a stored value, old rows keep their identity
        conn.execute("UPDATE voice_clips SET engine=? WHERE engine=?", (SPOTTER_ENGINE, _LEGACY_SPOTTER_ENGINE))
        conn.commit()
        _ENGINE_RENAMED.add(db_path)
    return conn


def new_clip_id(ts: float) -> str:
    return "%s-%s" % (time.strftime("%Y%m%dT%H%M%S", time.localtime(ts)), secrets.token_hex(3))


def _ffmpeg() -> str | None:
    configured = os.environ.get("FFMPEG")
    if configured and os.access(configured, os.X_OK):
        return configured
    return shutil.which("ffmpeg")


def encode(pcm: bytes, rate: int) -> tuple[bytes, str]:
    """(bytes, extension): 24 kbit/s Opus at 16 kHz; a 16 kHz WAV when ffmpeg is missing or fails."""
    binary = _ffmpeg()
    if binary:
        try:
            done = subprocess.run([binary, "-v", "error", "-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", "pipe:0",
                                   "-ar", "16000", "-c:a", "libopus", "-b:a", "24k", "-application", "voip", "-f", "ogg", "pipe:1"],
                                  input=pcm, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=ENCODE_TIMEOUT, check=True)
            if done.stdout:
                return done.stdout, "opus"
        except (OSError, subprocess.SubprocessError):
            LOG.warning("voice_clip_opus_failed falling back to wav")
    import io
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(pcm)
    return buf.getvalue(), "wav"


def _write_private(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


def save(db_path: str, pcm: bytes, rate: int, meta: dict) -> str | None:
    """Archive one utterance and its row. Never raises; returns the clip id (None on failure).

    meta keys (all optional): ts, rms, peak, voiced_ms, floor_rms, contrast, engine, trigger, status, reason,
    transcript, asr_ms, silence_ms, final_ms."""
    try:
        ts = float(meta.get("ts") or time.time())
        clip_id = new_clip_id(ts)
        data, ext = encode(pcm, rate)
        directory = root() / time.strftime("%Y-%m-%d", time.localtime(ts))
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = directory / (clip_id + "." + ext)
        _write_private(path, data)
        row = {"id": clip_id, "ts": ts, "dialog_id": None, "path": str(path.relative_to(root())), "dur": len(pcm) / 2 / rate,
               "rate": rate, "bytes": len(data), "status": meta.get("status") or "sent"}
        for key in COLUMNS:
            if key not in row:
                row[key] = meta.get(key)
        conn = connect(db_path)
        try:
            conn.execute("INSERT INTO voice_clips(%s) VALUES(%s)" % (",".join(COLUMNS), ",".join("?" * len(COLUMNS))),
                         [row[key] for key in COLUMNS])
            conn.commit()
        finally:
            conn.close()
        return clip_id
    except Exception as exc:  # the archive must never break a voice turn
        LOG.warning("voice_clip_save_failed class=%s", type(exc).__name__)
        return None


def clip_file(db_path: str, clip_id: str) -> Path | None:
    """Absolute path of an archived clip, or None. The id is validated; the path never leaves the archive root."""
    if not CLIP_ID.match(clip_id or ""):
        return None
    conn = connect(db_path)
    try:
        found = conn.execute("SELECT path FROM voice_clips WHERE id=?", (clip_id,)).fetchone()
    finally:
        conn.close()
    if not found:
        return None
    base = root().resolve()
    full = (base / found[0]).resolve()
    if base not in full.parents or not full.is_file():
        return None
    return full


def _rows(conn: sqlite3.Connection, where: str, args: tuple) -> list[dict]:
    conn.row_factory = sqlite3.Row
    return [dict(row) for row in conn.execute("SELECT %s FROM voice_clips WHERE %s ORDER BY ts" % (",".join(COLUMNS), where), args)]


def _words(text) -> str:
    return " ".join(re.findall(r"\w+", str(text or "").lower().replace("ё", "е")))


def _asks(actions_json, transcript) -> bool:
    """Does a text dialog's request log hold the command the speaker recognised («Fast intent for text '<command>'»)?"""
    try:
        requests = json.loads(actions_json or "[]")
    except ValueError:
        return False
    wanted = _words(transcript)
    return wanted != "" and any(isinstance(r, dict) and r.get("kind") == "запрос" and _words(r.get("text")) == wanted for r in requests)


MAX_DIALOG_S = 6 * 3600      # a dialog longer than this is not looked for: it bounds the range scan of the ts_start index
UNLINKED = 1e9               # the price of leaving a clip with no dialog in the in-order matching: any real distance is cheaper
SETTLE_S = 30                # a clip is linked only once it is this old (the dialog row has settled); younger ones only take part in the matching
OPEN_WAIT_S = 300            # a clip that could belong to a dialog still being answered waits this long for the dialog's «ended» line
# The end a dialog holds a clip to: its «ended» line plus a 15 s tail. A dialog with no «ended» line (a restart of the quasar container cut it, or
# it is still being answered) has no end to hold a clip by: it is taken to last until the next dialog of its station starts, one hour at most, so
# that it does not collect the clips of the dialogs that came after it, and it gets no tail (it is replaced, not ended).
DIALOG_END = ("COALESCE(d.ts_end+15, MIN(d.ts_start+3600, COALESCE((SELECT MIN(n.ts_start) FROM dialogs n WHERE n.kind=d.kind "
              "AND n.station IS d.station AND n.ts_start>d.ts_start), d.ts_start+3600)))")
# Both bounds are on ts_start itself, so the dialogs_ts index answers the range; the end of the dialog only filters what it returned.
# Columns: id, station, ts_start, actions, ts_end (None: the dialog has no «ended» line).
DIALOGS_AROUND = ("SELECT d.id, d.station, d.ts_start, d.actions, d.ts_end FROM dialogs d WHERE d.kind=? AND d.ts_start BETWEEN ? AND ? "
                  "AND ?<=" + DIALOG_END)


def _dialogs_around(conn: sqlite3.Connection, kind: str, ts: float) -> list[tuple]:
    return conn.execute(DIALOGS_AROUND, (kind, ts - MAX_DIALOG_S, ts + 5, ts)).fetchall()


def _in_order(clips: list[tuple[str, float]], dialogs: dict[str, float], fits: dict[str, set[str]]) -> dict[str, str]:
    """One recording to one dialog, in the order they happened: clip id -> dialog id for `clips` [(id, ts)] and the candidate `dialogs`
    {id: ts_start}; `fits[clip id]` are the dialog ids that may hold the clip. Two identical commands seconds apart with delayed audio
    would each pick the nearer, later dialog; matching the sorted clips to the sorted dialogs without crossing gives the first the first. The cost
    is the distance in time. Clips with no feasible dialog stay unlinked."""
    clips = sorted(clips, key=lambda c: c[1])
    ordered = sorted(dialogs, key=lambda d: dialogs[d])

    def cost(clip, dialog_id):
        return abs(dialogs[dialog_id] - clip[1])

    rows, cols = len(clips), len(ordered)
    best = [[0.0] * (cols + 1) for _ in range(rows + 1)]
    for i in range(rows - 1, -1, -1):
        best[i][cols] = best[i + 1][cols] + UNLINKED
        for j in range(cols - 1, -1, -1):
            options = [best[i + 1][j] + UNLINKED, best[i][j + 1]]
            if ordered[j] in fits[clips[i][0]]:
                options.append(cost(clips[i], ordered[j]) + best[i + 1][j + 1])
            best[i][j] = min(options)
    links, i, j = {}, 0, 0
    while i < rows and j < cols:
        if ordered[j] in fits[clips[i][0]] and best[i][j] == cost(clips[i], ordered[j]) + best[i + 1][j + 1]:
            links[clips[i][0]] = ordered[j]
            i, j = i + 1, j + 1
        elif best[i][j] == best[i][j + 1]:
            j += 1
        else:
            i += 1
    return links


def _match_spotters(group: list[tuple[str, float, str | None]], dialogs: dict[str, tuple[str | None, float]],
                    fits: dict[str, set[str]]) -> dict[str, str]:
    """`_in_order` for the clips [(id, ts, station)] of one command and the dialogs {id: (station, ts_start)} offered to them. The station is a
    preference, not a filter (dialogs imported from the quasar log all carry the default station), and a preference must not be paid for with
    the order: a clip of a known station is matched first to the dialogs of that station alone, the rest then take what is left."""
    links: dict[str, str] = {}
    for station in {c[2] for c in group if c[2] is not None}:
        own = {d: started for d, (dialog_station, started) in dialogs.items() if dialog_station == station}
        links.update(_in_order([(c[0], c[1]) for c in group if c[2] == station], own, fits))
    taken = set(links.values())
    rest = {d: started for d, (_, started) in dialogs.items() if d not in taken}
    links.update(_in_order([(c[0], c[1]) for c in group if c[0] not in links], rest, fits))
    return links


def link_dialogs(db_path: str, deferred: set[str] | None = None) -> int:
    """Attach unlinked clips (older than SETTLE_S, so the dialog row has settled) to the dialog whose window holds them.
    A clip the gateway cut belongs to a voice dialog (the one running at its cut). One the speaker recognised on the device (trigger
    `spotter`) belongs to the text dialog that asked the same words, one recording to one dialog and in the order they happened
    (`_match_spotters`), preferring one of its own station (a command the device ran alone stays unlinked rather than join a neighbour's
    dialog): commands are said in quick succession and carry no wake word, so «the latest» would hand the first one to the second's dialog,
    and with delayed audio so would «the nearest». The order is only known among the recordings that are present, and the linkers run
    whenever a clip is waiting (the feed every few seconds, every dashboard page), not once for a whole burst: the younger recordings of the
    same command take part in the matching though they are not linked yet, so the first one does not take the second's dialog. A dialog
    another recording already holds is not offered again. A voice clip that could belong to a dialog still being answered waits for its
    «ended» line (OPEN_WAIT_S): its id is added to `deferred` when given, so that the clip feed does not post it unlinked meanwhile."""
    conn = connect(db_path)
    try:
        now = time.time()
        settled = now - SETTLE_S
        clips = conn.execute("SELECT id, ts, trigger, station, transcript FROM voice_clips WHERE dialog_id IS NULL ORDER BY ts").fetchall()
        linked = 0
        spotter = {}   # words -> [(clip id, ts, station)], and the candidate dialogs of those clips
        dialogs: dict[str, tuple] = {}
        fits: dict[str, set[str]] = {}
        for clip_id, ts, trigger, station, transcript in clips:
            if trigger == SPOTTER_TRIGGER:   # only the dialog of the same words: a command the device ran alone has no dialog, never a neighbour's
                found = [d for d in _dialogs_around(conn, "text", ts) if _asks(d[3], transcript)]
                if found:
                    spotter.setdefault(_words(transcript), []).append((clip_id, ts, station))
                    fits[clip_id] = {d[0] for d in found}
                    dialogs.update({d[0]: (d[1], d[2]) for d in found})
                continue
            if ts >= settled:
                continue
            voice = _dialogs_around(conn, "voice", ts)
            if voice:
                # The dialog running when the clip was cut: the latest that started at or before it and had not ended. Failing that the
                # nearest dialog to start up to 5 s AFTER the clip (its «started» line can trail the first clip), and only then one that
                # ended within the 15 s tail. Otherwise the next dialog's lead window, overlapping the one still open, took the clip of the
                # open one (2026-11-27 18:24, «Червоный, это какой?»), and a dialog that had just ended took the wake word of the next.
                # A dialog with no «ended» line is either still being answered or never ended, and nothing in the archive tells which. When
                # the clip could as well belong to another dialog (one that covers its cut, or one that starts after it) it waits for that
                # «ended» line (the answer is then known) for OPEN_WAIT_S; after that the dialog counts as never ended and is not taken to be
                # running, or it would hold the first clip of the dialog after it. Alone, it is the only dialog the clip can belong to.
                running = [d for d in voice if d[4] is not None and d[2] <= ts <= d[4]]
                upcoming = [d for d in voice if d[2] > ts]
                if (running or upcoming) and any(d[4] is None and d[2] <= ts for d in voice) and now - ts < OPEN_WAIT_S:
                    if deferred is not None:
                        deferred.add(clip_id)
                    continue
                best = max(running, key=lambda d: d[2]) if running else min(upcoming, key=lambda d: d[2]) if upcoming else max(voice, key=lambda d: d[2])
                # Conditional: another linker (the feed, a dashboard request) may have linked this clip since the SELECT.
                linked += conn.execute("UPDATE voice_clips SET dialog_id=? WHERE id=? AND dialog_id IS NULL", (best[0], clip_id)).rowcount
        if dialogs:
            held = {row[0] for row in conn.execute(
                "SELECT dialog_id FROM voice_clips WHERE trigger=? AND dialog_id IS NOT NULL AND ts BETWEEN ? AND ?",
                (SPOTTER_TRIGGER, min(c[1] for group in spotter.values() for c in group) - MAX_DIALOG_S,
                 max(c[1] for group in spotter.values() for c in group) + MAX_DIALOG_S))}
            ready = {c[0] for group in spotter.values() for c in group if c[1] < settled}   # a younger recording only holds its place in the order
            for group in spotter.values():
                offered = {d: dialogs[d] for d in {d for c in group for d in fits[c[0]]} - held}
                for clip_id, dialog_id in _match_spotters(group, offered, fits).items():
                    if clip_id in ready:
                        linked += conn.execute("UPDATE voice_clips SET dialog_id=? WHERE id=? AND dialog_id IS NULL", (dialog_id, clip_id)).rowcount
        conn.commit()
        return linked
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc) and "locked" not in str(exc):  # the dialogs table is created later; a busy archive retries
            raise
        return 0
    finally:
        conn.close()


def clips_for_dialog(db_path: str, dialog_id: str, link: bool = True) -> list[dict]:
    """Clips of one dialog, oldest first (back-fills the link first unless the caller linked the whole page already)."""
    if link:
        link_dialogs(db_path)
    conn = connect(db_path)
    try:
        return _rows(conn, "dialog_id=?", (dialog_id,))
    finally:
        conn.close()


def clip_by_id(db_path: str, clip_id: str) -> dict | None:
    """One archived clip row (links its dialog first when it has none), or None for an unknown id."""
    if not CLIP_ID.match(clip_id):
        return None
    link_dialogs(db_path)
    conn = connect(db_path)
    try:
        rows = _rows(conn, "id=?", (clip_id,))
    finally:
        conn.close()
    return rows[0] if rows else None


def usage(db_path: str) -> dict:
    """Totals for the Services tab: clip count, bytes on disk, oldest clip, retention window."""
    conn = connect(db_path)
    try:
        count, size, oldest = conn.execute("SELECT COUNT(*), COALESCE(SUM(bytes),0), MIN(ts) FROM voice_clips").fetchone()
    finally:
        conn.close()
    return {"clips": count, "bytes": size, "oldest": oldest, "retention_days": retention_days(), "path": str(root())}


def prune(db_path: str, now: float | None = None) -> int:
    """Delete clips past the retention window (file, then row); returns how many were removed."""
    cutoff = (now or time.time()) - retention_days() * 86400
    conn = connect(db_path)
    removed = 0
    try:
        for clip_id, rel in conn.execute("SELECT id, path FROM voice_clips WHERE ts<?", (cutoff,)).fetchall():
            try:
                (root() / rel).unlink(missing_ok=True)
            except OSError:
                continue
            for (variant_rel,) in conn.execute("SELECT path FROM voice_clip_variants WHERE clip_id=?", (clip_id,)).fetchall():
                try:
                    (root() / variant_rel).unlink(missing_ok=True)
                except OSError:
                    pass
            conn.execute("DELETE FROM voice_clip_variants WHERE clip_id=?", (clip_id,))
            conn.execute("DELETE FROM clip_hypotheses WHERE clip_id=?", (clip_id,))
            conn.execute("DELETE FROM voice_clips WHERE id=?", (clip_id,))
            removed += 1
        conn.commit()
    finally:
        conn.close()
    for directory in sorted(root().glob("*-*-*")) if root().is_dir() else []:
        try:
            directory.rmdir()  # only succeeds when empty
        except OSError:
            pass
    return removed


def save_variant(db_path: str, clip_id: str, variant: str, pcm: bytes, rate: int, engine: str | None = None, ms: int | None = None) -> bool:
    """Store a processed copy next to the original clip (<id>.<variant>.<ext>). Never raises; True when stored."""
    try:
        if not CLIP_ID.match(clip_id or "") or not re.fullmatch(r"[a-z0-9_]{1,24}", variant or ""):
            return False
        original = clip_file(db_path, clip_id)
        if original is None:
            return False
        data, ext = encode(pcm, rate)
        path = original.with_name("%s.%s.%s" % (clip_id, variant, ext))
        path.unlink(missing_ok=True)
        _write_private(path, data)
        conn = connect(db_path)
        try:
            conn.execute("INSERT OR REPLACE INTO voice_clip_variants(clip_id, variant, path, bytes, ts, engine, ms) VALUES(?,?,?,?,?,?,?)",
                         (clip_id, variant, str(path.relative_to(root())), len(data), time.time(), engine, ms))
            conn.commit()
        finally:
            conn.close()
        return True
    except Exception as exc:
        LOG.warning("voice_clip_variant_failed class=%s", type(exc).__name__)
        return False


def save_hypotheses(db_path: str, clip_id: str, source: str, primary_text: str | None, nbest: dict, ms: int | None, ts: float | None = None) -> bool:
    """Keep the recognition alternatives (a second recogniser's NBest, as_dict() form) of an archived clip; one row per clip,
    the later write replaces the earlier. Never raises; True when stored."""
    try:
        if not CLIP_ID.match(clip_id or ""):
            return False
        encoded = json.dumps(nbest, ensure_ascii=False)
        conn = connect(db_path)
        try:
            conn.execute("INSERT OR REPLACE INTO clip_hypotheses(clip_id, ts, source, primary_text, nbest, ms) VALUES(?,?,?,?,?,?)",
                         (clip_id, time.time() if ts is None else ts, source, primary_text, encoded, ms))
            conn.commit()
        finally:
            conn.close()
        return True
    except Exception as exc:
        LOG.warning("clip_hypotheses_failed class=%s", type(exc).__name__)
        return False


def hypotheses_of(db_path: str, clip_id: str) -> dict | None:
    """{clip_id, ts, source, primary_text, nbest (dict), ms} stored for a clip, or None (unknown clip, unreadable database)."""
    try:
        if not CLIP_ID.match(clip_id or ""):
            return None
        conn = connect(db_path)
        try:
            row = conn.execute("SELECT clip_id, ts, source, primary_text, nbest, ms FROM clip_hypotheses WHERE clip_id=?", (clip_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return {"clip_id": row[0], "ts": row[1], "source": row[2], "primary_text": row[3], "nbest": json.loads(row[4]), "ms": row[5]}
    except Exception as exc:
        LOG.warning("clip_hypotheses_read_failed class=%s", type(exc).__name__)
        return None


def variants_for(db_path: str, clip_ids: list[str]) -> dict[str, list[str]]:
    """{clip_id: [variant, ...]} for the given clips (empty lists omitted)."""
    if not clip_ids:
        return {}
    conn = connect(db_path)
    try:
        marks = ",".join("?" * len(clip_ids))
        found: dict[str, list[str]] = {}
        for clip_id, variant in conn.execute("SELECT clip_id, variant FROM voice_clip_variants WHERE clip_id IN (%s) ORDER BY variant" % marks, clip_ids):
            found.setdefault(clip_id, []).append(variant)
        return found
    finally:
        conn.close()


def variant_file(db_path: str, clip_id: str, variant: str) -> Path | None:
    """Absolute path of a processed copy, or None (same containment rules as clip_file)."""
    if not CLIP_ID.match(clip_id or ""):
        return None
    conn = connect(db_path)
    try:
        found = conn.execute("SELECT path FROM voice_clip_variants WHERE clip_id=? AND variant=?", (clip_id, variant)).fetchone()
    finally:
        conn.close()
    if not found:
        return None
    base = root().resolve()
    full = (base / found[0]).resolve()
    return full if base in full.parents and full.is_file() else None
