"""asr_correct.py: the guards between the model's guess and what the speaker does with it (ticket #90).

The real row: 2026-11-15 21:35, raw «Лисы.» (a 0.7 s fragment of the wake word), corrected «включи Звери», confidence 0.86, mode confirm: the
speaker offered to play an artist to someone who had only said its name."""
import os
import sqlite3
import tempfile
import unittest

import asr_correct

SETTINGS = dict(asr_correct.DEFAULTS)


def decide(reply, raw):
    return asr_correct.decide(asr_correct.parse_reply(reply, raw), raw, SETTINGS)


class FragmentsAreNotCommands(unittest.TestCase):
    def test_the_stored_row_is_ignored(self):
        result = decide("86|M|включи Звери", "Лисы.")
        self.assertEqual(result["mode"], "ignore")
        self.assertEqual(result["added"], 2)

    def test_a_single_word_never_gains_an_object(self):
        for raw, reply in (("Алиса.", "95|M|включи Звери"), ("ключи", "95|H|включи свет в гостиной"), ("Яндекс", "90|M|включи Eminem")):
            self.assertEqual(decide(reply, raw)["mode"], "ignore", raw)

    def test_a_wake_fragment_of_several_words_is_not_repaired(self):
        self.assertEqual(decide("90|M|включи музыку", "лиса лиса")["mode"], "ignore")

    def test_a_real_repair_is_untouched(self):
        self.assertEqual(decide("93|H|громкость семь", "кромкость семь")["mode"], "act")
        self.assertEqual(decide("92|H|громкость 5", "урок из 5")["mode"], "act")
        self.assertEqual(decide("90|M|прибавь громкость", "прибавь громкос")["mode"], "act")

    def test_a_one_word_substitution_is_untouched(self):
        result = decide("90|M|громкость", "громкос")
        self.assertEqual((result["mode"], result["added"]), ("act", 0))

    def test_a_short_command_with_words_it_heard_is_untouched(self):
        self.assertEqual(decide("85|T|поставь таймер на десять минут", "таймер на десять минут")["mode"], "confirm")


class RewritesThatAddedWordsAreCounted(unittest.TestCase):
    def rows(self, path):
        conn = sqlite3.connect(path)
        try:
            return conn.execute("SELECT raw, corrected, mode, added FROM asr_corrections ORDER BY id").fetchall()
        finally:
            conn.close()

    def test_the_table_keeps_the_count(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "dialogs.sqlite3")
            asr_correct.log_correction(path, "Лисы.", {**decide("86|M|включи Звери", "Лисы."), "status": "ok", "ms": 5, "model": "m"})
            asr_correct.log_correction(path, "кромкость семь", {**decide("93|H|громкость семь", "кромкость семь"), "status": "ok", "ms": 5, "model": "m"})
            self.assertEqual(self.rows(path), [("Лисы.", "включи Звери", "ignore", 2), ("кромкость семь", "громкость семь", "act", 0)])

    def test_a_table_made_before_the_column_is_extended(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "dialogs.sqlite3")
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE asr_corrections(id INTEGER PRIMARY KEY, ts REAL NOT NULL, raw TEXT NOT NULL, corrected TEXT NOT NULL, "
                         "confidence REAL, intent TEXT, mode TEXT NOT NULL, status TEXT NOT NULL, ms INTEGER, model TEXT, source TEXT)")
            conn.commit()
            conn.close()
            asr_correct.log_correction(path, "Лисы.", {**decide("86|M|включи Звери", "Лисы."), "status": "ok", "ms": 5, "model": "m"})
            self.assertEqual(self.rows(path)[0][3], 2)


if __name__ == "__main__":
    unittest.main()
