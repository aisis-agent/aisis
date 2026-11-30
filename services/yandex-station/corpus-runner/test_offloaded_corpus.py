"""Inert contracts for the source-equivalent corpus evidence boundary."""

import importlib.util
import hashlib
import io
import json
import os
from pathlib import Path
import pwd
import subprocess
import shutil
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("offloaded_corpus", HERE / "offloaded_corpus.py")
gate = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = gate
SPEC.loader.exec_module(gate)


class SummaryTests(unittest.TestCase):
    def test_complete_summary_requires_real_zero_exit(self):
        self.assertEqual(
            gate.suite_result("corpus", 0, "noise\nИТОГ: 469/469 (100.0%)\n"),
            {"exit_code": 0, "passed": 469, "total": 469},
        )
        with self.assertRaisesRegex(ValueError, "exit"):
            gate.suite_result("corpus", 7, "ИТОГ: 469/469 (100.0%)\n")

    def test_dialog_total_is_fixed_not_merely_equal(self):
        self.assertEqual(
            gate.suite_result("dialogs", 0, "ДИАЛОГИ: 195/195\n"),
            {"exit_code": 0, "passed": 195, "total": 195},
        )
        with self.assertRaisesRegex(ValueError, "total"):
            gate.suite_result("dialogs", 0, "ДИАЛОГИ: 1/1\n")

    def test_missing_duplicate_partial_and_embedded_summaries_fail(self):
        bad = (
            "", "ИТОГ: 468/469\n", "ИТОГ: 469/469\nИТОГ: 469/469\n",
            "fake ИТОГ: 469/469\n", "ИТОГ: 0/0\n",
        )
        for text in bad:
            with self.subTest(text=text), self.assertRaises(ValueError):
                gate.suite_result("corpus", 0, text)

    def test_both_modes_and_both_suites_are_required(self):
        modes = [
            {"name": name, "grammar_hook": mode,
             "corpus": {"exit_code": 0, "passed": 469, "total": 469},
             "dialogs": {"exit_code": 0, "passed": 195, "total": 195}}
            for name, mode in (("stage", "off"), ("prod", "shadow"))
        ]
        gate.validate_results(modes, "shadow")
        for change in ("missing", "duplicate", "mode", "exit", "count"):
            rows = json.loads(json.dumps(modes))
            if change == "missing":
                rows.pop()
            elif change == "duplicate":
                rows[1] = rows[0]
            elif change == "mode":
                rows[1]["grammar_hook"] = "on"
            elif change == "exit":
                rows[1]["corpus"]["exit_code"] = 9
            else:
                rows[1]["dialogs"]["total"] = 1
            with self.subTest(change=change), self.assertRaises(ValueError):
                gate.validate_results(rows, "shadow")


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.archive = self.root / "payload.tar.gz"
        self.destination = self.root / "output"
        self.destination.mkdir()
        self.entries = {"src/example.ts": {"type": "file", "mode": 0o664,
                         "bytes": 3, "sha256": gate.digest(b"one")}}

    def archive_file(self, name="src/example.ts", data=b"one", mode=0o664, kind=tarfile.REGTYPE):
        with tarfile.open(self.archive, "w:gz") as stream:
            member = tarfile.TarInfo(name)
            member.type = kind
            member.mode = mode
            member.size = len(data) if kind == tarfile.REGTYPE else 0
            member.linkname = "../../outside"
            stream.addfile(member, io.BytesIO(data) if member.isfile() else None)

    def test_private_parent_preserves_the_declared_original_file_mode(self):
        self.archive_file()
        gate.extract_payload(self.archive, self.destination, self.entries)

        self.assertEqual((self.destination / "src/example.ts").read_bytes(), b"one")
        self.assertEqual((self.destination / "src/example.ts").stat().st_mode & 0o777, 0o664)

    def test_paths_links_and_bytes_cannot_escape_the_declared_payload(self):
        cases = [("../outside", b"one", tarfile.REGTYPE, "unsafe archive path"),
                 ("src/undeclared.ts", b"one", tarfile.REGTYPE, "unexpected archive member"),
                 ("src/example.ts", b"two", tarfile.REGTYPE, "file content differs"),
                 ("src/example.ts", b"", tarfile.LNKTYPE, "unsafe archive member type")]
        for index, (name, data, kind, error) in enumerate(cases):
            with self.subTest(name=name, kind=kind):
                self.archive_file(name, data, kind=kind)
                destination = self.root / str(index)
                destination.mkdir()
                with self.assertRaisesRegex(ValueError, error):
                    gate.extract_payload(self.archive, destination, self.entries)

    def test_archive_mode_mismatch_is_not_silently_normalized(self):
        self.entries["src/example.ts"]["mode"] = 0o644
        self.archive_file(mode=0o664)
        with self.assertRaisesRegex(ValueError, "mode"):
            gate.extract_payload(self.archive, self.destination, self.entries)


class AdapterLayerTests(unittest.TestCase):
    def setUp(self):
        files = []
        self.source = HERE.parent / "code"
        for name in gate.ADAPTER_FILES:
            data = (self.source / name).read_bytes()
            git_object = b"blob " + str(len(data)).encode() + b"\0" + data
            files.append({"repo_path": "services/yandex-station/code/" + name,
                          "archive_path": "verification/adapter/" + name,
                          "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "mode": 0o644,
                          "git_blob": hashlib.sha1(git_object, usedforsecurity=False).hexdigest()})
        self.manifest = {"adapter_layer": {"schema": "aisis-adapter-layer-source/v1",
                         "source_repo": "https://github.com/alex-mextner/aisis",
                         **gate.ADAPTER_REVISION, "files": files},
                         "inventory": {"source_files": [], "packages": [], "links": []}, "fixtures": []}

    def test_pinned_revision_matches_current_adapter_files(self):
        # ADAPTER_REVISION names the commit whose tree the manifest must come from; if the
        # adapter files change (new grammar bundle) without a re-pin, the pinned commit no
        # longer contains the bytes in ADAPTER_FILES.
        commit = gate.ADAPTER_REVISION["source_commit"]
        root = HERE.parents[2]
        probe = subprocess.run(["git", "cat-file", "-e", commit + "^{commit}"], cwd=root,
                               capture_output=True)
        self.assertEqual(probe.returncode, 0, "pinned adapter commit is missing; fetch full history")
        tree = subprocess.run(["git", "rev-parse", commit + "^{tree}"], cwd=root, check=True,
                              capture_output=True, text=True).stdout.strip()
        self.assertEqual(tree, gate.ADAPTER_REVISION["source_tree"])
        for name, checksum in gate.ADAPTER_FILES.items():
            data = subprocess.run(
                ["git", "show", commit + ":services/yandex-station/code/" + name], cwd=root,
                check=True, capture_output=True).stdout
            with self.subTest(name=name):
                self.assertEqual(hashlib.sha256(data).hexdigest(), checksum)
                self.assertEqual((self.source / name).read_bytes(), data)

    def test_reviewed_adapter_files_are_not_claimed_as_quasar_image_files(self):
        gate.validate_adapter_layer(self.manifest)
        self.assertEqual(gate.inventory_entries(self.manifest, include_fixtures=False), {})
        exported = gate.inventory_entries(self.manifest)
        self.assertEqual(set(exported), {"verification/adapter/" + name for name in gate.ADAPTER_FILES})

    def test_changed_adapter_authority_paths_or_bytes_are_rejected(self):
        for change in ("revision", "path", "hash", "extra"):
            manifest = json.loads(json.dumps(self.manifest))
            adapter = manifest["adapter_layer"]
            if change == "revision":
                adapter["source_commit"] = "0" * 40
            elif change == "path":
                adapter["files"][0]["archive_path"] = "../outside.py"
            elif change == "hash":
                adapter["files"][0]["sha256"] = "0" * 64
            else:
                adapter["files"].append(dict(adapter["files"][0]))
            with self.subTest(change=change), self.assertRaises(ValueError):
                gate.validate_adapter_layer(manifest)

    def test_compiled_grammar_and_git_blob_provenance_are_both_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for item in self.manifest["adapter_layer"]["files"]:
                path = root / item["archive_path"]
                path.parent.mkdir(parents=True, exist_ok=True)
                name = item["repo_path"].removeprefix("services/yandex-station/code/")
                path.write_bytes((self.source / name).read_bytes())
            gate.verify_adapter_bundle(root, self.manifest)
            changed = json.loads(json.dumps(self.manifest))
            changed["adapter_layer"]["files"][0]["git_blob"] = "0" * 40
            with self.assertRaisesRegex(ValueError, "Git blob"):
                gate.verify_adapter_bundle(root, changed)
            bundle = root / "verification/adapter/intent_grammar/grammar/ru.json"
            data = json.loads(bundle.read_text())
            data["source_sha256"] = "0" * 64
            bundle.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "grammar provenance"):
                gate.verify_adapter_bundle(root, self.manifest)

class NativeEvidenceTests(unittest.TestCase):
    def test_only_the_selected_raw_ledger_line_is_parsed(self):
        command = ["python3", "offloaded_corpus.py", "run"]
        row = {"event": "run", "cmd": "python3 offloaded_corpus.py run",
               "pod_id": "chosen", "exit": 0, "command_s": 12}
        chosen = (json.dumps(row) + "\n").encode()
        duplicate_keys = b'{"event":"other","event":"duplicate"}\n'
        torn_tail = b'{"event":"run","cmd":'
        found, line_sha = gate.matching_ledger(
            duplicate_keys + chosen + torn_tail, command, "chosen", gate.digest(chosen))
        self.assertEqual(found, row)
        self.assertEqual(line_sha, gate.digest(chosen))
        for invalid in (duplicate_keys, torn_tail):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                gate.matching_ledger(invalid, command, "chosen", gate.digest(invalid))

    def test_explicit_native_identity_selects_one_success_after_a_failed_attempt(self):
        command = ["python3", "offloaded_corpus.py", "run"]
        base = {"event": "run", "cmd": "python3 offloaded_corpus.py run", "command_s": 12}
        failed = (json.dumps({**base, "pod_id": "previous", "exit": 124}) + "\n").encode()
        chosen = (json.dumps({**base, "pod_id": "chosen", "exit": 0}) + "\n").encode()
        another = (json.dumps({**base, "pod_id": "other", "exit": 0}) + "\n").encode()
        row, line_sha = gate.matching_ledger(failed + chosen + another, command, "chosen", gate.digest(chosen))
        self.assertEqual(row["pod_id"], "chosen")
        self.assertEqual(line_sha, gate.digest(chosen))
        with self.assertRaises(ValueError):
            gate.matching_ledger(failed + chosen, command, "previous", gate.digest(failed))

    def test_lifecycle_requires_the_whole_ordered_selected_native_execution(self):
        row = {"pod_id": "chosen", "cmd": "python3 offloaded_corpus.py run"}
        command = ["python3", "offloaded_corpus.py", "run"]
        run_path = Path("/owner/.cache/runpod-run/runs/real.log")
        output = b"real command output\n"
        pieces = ["runpod-run: waiting for pod chosen to answer ssh…\n",
                  "runpod-run: running as runner: python3 offloaded_corpus.py run\n",
                  output.decode(),
                  "runpod-run: exit 0 after 25s (log: /owner/.cache/runpod-run/runs/real.log)\n",
                  "runpod-run: pod chosen terminated\n"]
        gate.validate_lifecycle("".join(pieces).encode(), row, command, run_path, output)
        invalid = [pieces[-1], "".join(reversed(pieces)),
                   "".join(pieces).replace("real.log", "another.log"),
                   "".join(pieces).replace("real command output", "copied success"),
                   "".join(pieces) + "runpod-run: COULD NOT terminate pod chosen\n"]
        for text in invalid:
            with self.subTest(text=text), self.assertRaises(ValueError):
                gate.validate_lifecycle(text.encode(), row, command, run_path, output)

    def test_native_record_must_be_real_success_and_unambiguous(self):
        command = ["python3", "offloaded_corpus.py", "run"]
        row = {"event": "run", "cmd": "python3 offloaded_corpus.py run", "pod_id": "pod-one",
               "command_s": 12, "exit": 0}
        encoded = (json.dumps(row) + "\n").encode()
        found, line_hash = gate.matching_ledger(encoded, command)
        self.assertEqual(found["pod_id"], "pod-one")
        self.assertEqual(line_hash, gate.digest(encoded))
        invalid = [b"", encoded + encoded,
                   (json.dumps({**row, "exit": 7}) + "\n").encode(),
                   (json.dumps({**row, "event": "dedup", "command_s": 0}) + "\n").encode(),
                   (json.dumps({**row, "command_s": None}) + "\n").encode()]
        for data in invalid:
            with self.subTest(data=data), self.assertRaises(ValueError):
                gate.matching_ledger(data, command)

    def test_receipt_and_selected_native_logs_must_be_private(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ledger.jsonl"
            path.write_bytes(b"evidence")
            path.chmod(0o600)
            self.assertEqual(gate.private_bytes(path), b"evidence")
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                gate.private_bytes(path)


class ActionsEvidenceTests(unittest.TestCase):
    """A receipt built from a GitHub Actions job: GitHub's own run, job, log and workflow must say it passed, now."""

    MANIFEST_SHA = "a" * 64
    BUNDLE_SHA = "b" * 64

    def setUp(self):
        self.manifest = {"execution_kind": "actions-source", "prod_grammar_hook": "on",
                         "actions": {"repository": "owner/private-ci", "workflow": ".github/workflows/corpus.yml",
                                     "ref": "refs/heads/main"},
                         "runner_revision": {"commit": "c" * 40, "tree": "d" * 40,
                                             "sha256": gate.file_digest(gate.__file__)}}
        self.github = {"repository": "owner/private-ci", "run_id": 7, "run_attempt": 1, "sha": "f" * 40,
                       "workflow_ref": "owner/private-ci/.github/workflows/corpus.yml@refs/heads/main",
                       "ref": "refs/heads/main", "runner_commit": "c" * 40, "runner_tree": "d" * 40}
        self.record = self.record_for(self.MANIFEST_SHA, self.BUNDLE_SHA)

    def record_for(self, manifest_sha, bundle_sha):
        self.result = {
            "schema": "aisis-corpus-result/v1", "execution_kind": "actions-source",
            "image_executed_remote": False, "manifest_sha256": manifest_sha, "bundle_sha256": bundle_sha,
            "runner_sha256": self.manifest["runner_revision"]["sha256"], "node_sha256": gate.NODE_SHA,
            "test_runtime_inputs": gate.TEST_RUNTIME_INPUTS,
            "python_runtime": {"implementation": "CPython", "version": "3.12.0",
                               "executable": "/usr/bin/python3.12", "binary_sha256": "9" * 64},
            "modes": [{"name": name, "grammar_hook": grammar,
                       "corpus": {"exit_code": 0, "passed": 469, "total": 469},
                       "dialogs": {"exit_code": 0, "passed": 195, "total": 195}}
                      for name, grammar in (("stage", "off"), ("prod", "on"))],
            "github": self.github}
        record = {
            "run": {"id": 7, "run_attempt": 1, "repository": "owner/private-ci", "private": True,
                    "path": ".github/workflows/corpus.yml", "event": "workflow_dispatch",
                    "status": "completed", "conclusion": "success", "head_sha": "f" * 40,
                    "head_branch": "main",
                    "display_title": gate.actions_run_title(self.manifest, manifest_sha, bundle_sha)},
            "job": {"id": 9, "run_id": 7, "run_attempt": 1, "name": "corpus", "status": "completed",
                    "conclusion": "success", "head_sha": "f" * 40,
                    "runner_group_id": 0, "runner_group_name": "GitHub Actions",
                    "steps": [{"name": "Run corpus", "conclusion": "success"}]},
            "workflow_sha256": gate.WORKFLOW_SHA256, "runner_commit_tree": "d" * 40}
        return self.with_log(record, "2026-11-29T01:02:03.4567890Z noise\n2026-11-29T01:02:04.0000000Z "
                             + gate.MARKER + json.dumps(self.result) + "\n")

    @staticmethod
    def with_log(record, text):
        return {**record, "log": text, "log_sha256": gate.digest(text.encode())}

    def receipt_for(self, record, claim_from=None, manifest_sha=None, bundle_sha=None):
        """The receipt claims what `claim_from` (default: the record itself) says, and hashes `record` as evidence."""
        claimed, revision = claim_from or record, self.manifest["runner_revision"]
        data = (gate.canonical(record) + "\n").encode()
        return ({"schema": gate.RECEIPT_SCHEMA, "manifest_sha256": manifest_sha or self.MANIFEST_SHA,
                 "bundle_sha256": bundle_sha or self.BUNDLE_SHA,
                 "actions": {"repository": "owner/private-ci", "run_id": claimed["run"]["id"],
                             "job_id": claimed["job"]["id"], "head_sha": claimed["run"]["head_sha"],
                             "workflow_sha256": claimed["workflow_sha256"], "log_sha256": claimed["log_sha256"],
                             "aisis_commit": revision["commit"], "aisis_tree": revision["tree"],
                             "evidence_name": gate.EVIDENCE_NAME, "evidence_sha256": gate.digest(data)}}, data)

    def check(self, record=None, manifest=None, claim_from=None, **shas):
        receipt, data = self.receipt_for(record or self.record, claim_from, **shas)
        return gate.check_actions(receipt, manifest or self.manifest, data)

    def test_a_successful_declared_run_with_the_exact_result_is_accepted(self):
        self.assertEqual(self.check()["github"], self.github)

    def test_run_job_workflow_and_dispatch_must_all_match(self):
        changes = (("run", "conclusion", "failure"), ("run", "event", "push"), ("run", "repository", "owner/other"),
                   ("run", "path", ".github/workflows/other.yml"), ("run", "head_sha", "1" * 40),
                   ("run", "head_branch", "attacker"), ("run", "display_title", "corpus " + "1" * 40),
                   ("job", "conclusion", "failure"), ("job", "name", "other"), ("job", "id", 10),
                   ("job", "runner_group_id", 1), ("job", "runner_group_name", "Default"),
                   ("job", "steps", [{"name": "Run corpus", "conclusion": "skipped"}]), ("run", "private", False),
                   (None, "workflow_sha256", "1" * 64), (None, "log_sha256", "1" * 64),
                   (None, "runner_commit_tree", "1" * 40))
        for section, field, value in changes:
            record = json.loads(json.dumps(self.record))
            (record[section] if section else record)[field] = value
            with self.subTest(section=section, field=field), self.assertRaises(ValueError):
                self.check(record, claim_from=self.record)

    def test_a_receipt_for_another_manifest_bundle_or_revision_is_refused(self):
        with self.assertRaises(ValueError):
            self.check(manifest_sha="1" * 64)
        with self.assertRaises(ValueError):
            self.check(bundle_sha="1" * 64)
        receipt, data = self.receipt_for(self.record)
        for field, value in (("aisis_commit", "1" * 40), ("aisis_tree", "1" * 40), ("head_sha", "1" * 40),
                             ("workflow_sha256", "1" * 64), ("log_sha256", "1" * 64), ("run_id", 8), ("job_id", 10)):
            forged = {**receipt, "actions": {**receipt["actions"], field: value}}
            with self.subTest(field=field), self.assertRaises(ValueError):
                gate.check_actions(forged, self.manifest, data)
        extra = {**receipt, "actions": {**receipt["actions"], "extra": 1}}
        with self.assertRaises(ValueError):
            gate.check_actions(extra, self.manifest, data)
        other_tree = {**self.manifest, "runner_revision": {**self.manifest["runner_revision"], "tree": "1" * 40}}
        with self.assertRaises(ValueError):
            gate.check_actions(receipt, other_tree, data)

    def test_pinned_maintained_runner_digests_match_the_files(self):
        for name in sorted(gate.MAINTAINED_RUNNERS):
            self.assertEqual(gate.file_digest(HERE / name), gate.FIXTURES[name], name)

    def test_only_the_reviewed_workflow_file_is_admitted_whatever_the_manifest_or_receipt_say(self):
        self.assertEqual(gate.file_digest(HERE / "ci" / "corpus.yml"), gate.WORKFLOW_SHA256)
        printing_only = {**self.record, "workflow_sha256": "1" * 64}
        with self.assertRaises(ValueError):
            self.check(printing_only, claim_from=printing_only)

    def test_the_runner_commit_must_have_the_reviewed_tree_on_github(self):
        other_commit = {**self.record, "runner_commit_tree": "1" * 40}
        with self.assertRaises(ValueError):
            self.check(other_commit, claim_from=other_commit)

    def test_the_printed_identity_must_be_this_run_and_the_reviewed_revision(self):
        for field, value in (("run_id", 8), ("repository", "owner/other"), ("runner_tree", "1" * 40),
                             ("runner_commit", "1" * 40), ("sha", "1" * 40), ("workflow_ref", "x/y/z@main"),
                             ("ref", "refs/heads/other")):
            result = {**self.result, "github": {**self.github, field: value}}
            record = self.with_log(self.record, gate.MARKER + json.dumps(result) + "\n")
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.check(record)
        with self.assertRaises(ValueError):
            self.check(self.with_log(self.record, "no result here\n"))

    def test_a_runpod_manifest_cannot_use_actions_evidence(self):
        with self.assertRaises(ValueError):
            self.check(manifest={**self.manifest, "execution_kind": "runpod-source"})

    def test_the_actions_target_must_be_well_formed(self):
        gate.validate_actions_target(self.manifest["actions"])
        good = self.manifest["actions"]
        for target in (None, {}, {**good, "repository": "owner"}, {**good, "workflow": "scripts/a.yml"},
                       {**good, "ref": "main"}, {**good, "ref": "refs/tags/v1"}, {**good, "workflow_sha256": "x"},
                       {**good, "extra": 1}, {key: good[key] for key in ("repository", "workflow")}):
            with self.subTest(target=target), self.assertRaises(ValueError):
                gate.validate_actions_target(target)

    def job_environment(self):
        return {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted",
                "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REPOSITORY": "owner/private-ci",
                "GITHUB_REF": "refs/heads/main", "GITHUB_RUN_ID": "7", "GITHUB_RUN_ATTEMPT": "1",
                "GITHUB_SHA": "f" * 40,
                "GITHUB_WORKFLOW_REF": "owner/private-ci/.github/workflows/corpus.yml@refs/heads/main"}

    def test_the_declared_job_on_the_reviewed_clean_checkout_yields_the_identity_the_checker_accepts(self):
        clean = ("c" * 40, "d" * 40, False)
        with patch.dict(os.environ, self.job_environment(), clear=True), \
                patch.object(gate.os, "geteuid", return_value=1000), \
                patch.object(gate, "checkout_identity", return_value=clean):
            identity = gate.execution_context(self.manifest)
        self.assertEqual(identity, self.github)
        self.assertEqual(set(identity), gate.ACTIONS_RESULT_KEYS)
        record = self.with_log(self.record, gate.MARKER + json.dumps({**self.result, "github": identity}) + "\n")
        self.assertEqual(self.check(record, claim_from=record)["github"], identity)
        for name, state in (("another commit", ("1" * 40, "d" * 40, False)),
                            ("another tree", ("c" * 40, "1" * 40, False)), ("dirty", ("c" * 40, "d" * 40, True))):
            with self.subTest(name), patch.dict(os.environ, self.job_environment(), clear=True), \
                    patch.object(gate.os, "geteuid", return_value=1000), \
                    patch.object(gate, "checkout_identity", return_value=state), self.assertRaises(ValueError):
                gate.execution_context(self.manifest)
        with patch.dict(os.environ, self.job_environment(), clear=True), \
                patch.object(gate.os, "geteuid", return_value=0), \
                patch.object(gate, "checkout_identity", return_value=clean), self.assertRaises(ValueError):
            gate.execution_context(self.manifest)

    def test_the_run_must_start_in_the_declared_workflow_and_ref(self):
        base = self.job_environment()
        for key, value in (("GITHUB_REF", "refs/heads/other"), ("GITHUB_REPOSITORY", "owner/other"),
                           ("GITHUB_WORKFLOW_REF", "owner/private-ci/.github/workflows/corpus.yml@refs/heads/other"),
                           ("GITHUB_EVENT_NAME", "push"), ("RUNNER_ENVIRONMENT", "self-hosted")):
            with self.subTest(key=key), patch.dict(os.environ, {**base, key: value}, clear=True), \
                    patch.object(gate.os, "geteuid", return_value=1000), \
                    patch.object(gate, "checkout_identity", return_value=("c" * 40, "d" * 40, False)), \
                    self.assertRaises(ValueError):
                gate.execution_context(self.manifest)

    def test_the_checkout_identity_is_the_real_commit_tree_and_any_difference_from_it(self):
        with tempfile.TemporaryDirectory() as directory:
            def git(*arguments):
                return subprocess.check_output(["git", "-C", directory, "-c", "user.name=t", "-c", "user.email=t@t",
                                                *arguments], text=True).strip()

            git("init", "-q")
            (Path(directory) / "a").write_text("a")
            git("add", "a")
            git("commit", "-q", "-m", "a")
            commit, tree = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")
            self.assertEqual(gate.checkout_identity(directory), (commit, tree, False))
            (Path(directory) / "untracked").write_text("x")
            self.assertEqual(gate.checkout_identity(directory), (commit, tree, True))

    def evidence_directory(self, record):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        receipt, data = self.receipt_for(record)
        path = Path(directory.name) / gate.EVIDENCE_NAME
        path.write_bytes(data)
        path.chmod(0o600)
        return Path(directory.name), receipt

    def test_a_forged_receipt_with_self_consistent_evidence_is_refused_when_github_disagrees(self):
        forged = self.with_log(self.record, self.record["log"] + "forged line\n")
        directory, receipt = self.evidence_directory(forged)
        evidence = (directory / gate.EVIDENCE_NAME).read_bytes()
        self.assertEqual(gate.check_actions(receipt, self.manifest, evidence)["github"], self.github)
        with patch.object(gate, "fetch_actions_record", return_value=self.record), self.assertRaises(ValueError):
            gate.validate_actions(receipt, self.manifest, directory)
        failed = json.loads(json.dumps(self.record))
        failed["run"]["conclusion"] = "failure"
        with patch.object(gate, "fetch_actions_record", return_value=failed), self.assertRaises(ValueError):
            gate.validate_actions(receipt, self.manifest, directory)
        with patch.object(gate, "github_bytes", side_effect=ValueError("GitHub API request failed")), \
                self.assertRaises(ValueError):
            gate.validate_actions(receipt, self.manifest, directory)

    def test_the_genuine_receipt_is_accepted_only_while_github_still_reports_the_same_run(self):
        directory, receipt = self.evidence_directory(self.record)
        with patch.object(gate, "fetch_actions_record", return_value=self.record) as fetch:
            self.assertEqual(gate.validate_actions(receipt, self.manifest, directory)["github"], self.github)
        fetch.assert_called_once_with(self.manifest, 7)
        moved = {**self.record, "workflow_sha256": "1" * 64}
        with patch.object(gate, "fetch_actions_record", return_value=moved), self.assertRaises(ValueError):
            gate.validate_actions(receipt, self.manifest, directory)
        (directory / gate.EVIDENCE_NAME).chmod(0o644)
        with patch.object(gate, "fetch_actions_record", return_value=self.record), self.assertRaises(ValueError):
            gate.validate_actions(receipt, self.manifest, directory)

    def test_the_fetched_record_is_githubs_run_job_log_and_workflow(self):
        run = {"id": 7, "run_attempt": 1, "repository": {"full_name": "owner/private-ci", "private": True},
               "path": ".github/workflows/corpus.yml", "event": "workflow_dispatch", "status": "completed",
               "conclusion": "success", "head_sha": "f" * 40, "head_branch": "main",
               "display_title": self.record["run"]["display_title"]}
        jobs = [dict(self.record["job"])]
        requests = []

        def api(path, *options):
            requests.append((path, options))
            if path.endswith("/runs/7"):
                return json.dumps(run).encode()
            if path.endswith("/jobs"):
                return json.dumps({"jobs": jobs}).encode()
            if "/git/commits/" in path:
                return json.dumps({"tree": {"sha": "d" * 40}}).encode()
            return self.record["log"].encode() if path.endswith("/logs") else b"workflow"

        with patch.object(gate, "github_bytes", side_effect=api):
            record = gate.fetch_actions_record(self.manifest, 7)
        self.assertEqual(record["log"], self.record["log"])
        self.assertEqual(record["workflow_sha256"], gate.digest(b"workflow"))
        self.assertEqual((record["run"]["private"], record["runner_commit_tree"]), (True, "d" * 40))
        self.assertIn(("repos/owner/private-ci/contents/.github/workflows/corpus.yml?ref=" + "f" * 40,
                       ("-H", "Accept: application/vnd.github.raw+json")), requests)
        self.assertIn(("repos/aisis-agent/aisis/git/commits/" + "c" * 40, ()), requests)
        jobs.append(dict(jobs[0], id=10))
        with patch.object(gate, "github_bytes", side_effect=api), self.assertRaises(ValueError):
            gate.fetch_actions_record(self.manifest, 7)

    def collect(self, directory, second_fetch=None):
        manifest, bundle = Path(directory) / "manifest.json", Path(directory) / "payload.tar.gz"
        manifest.write_text(json.dumps(self.manifest))
        bundle.write_bytes(b"bundle")
        for path in (manifest, bundle):
            path.chmod(0o600)
        record = self.record_for(gate.file_digest(manifest), gate.file_digest(bundle))
        args = type("Args", (), {"manifest": str(manifest), "bundle": str(bundle), "run_id": 7,
                                 "output": str(Path(directory) / "corpus-receipt.json")})()
        with patch.object(gate, "validate_manifest", return_value={}), \
                patch.object(gate, "fetch_actions_record", side_effect=[record, second_fetch or record]):
            gate.collect_actions(args, lambda *a, **k: None)

    def listing(self, directory):
        return sorted(path.name for path in Path(directory).iterdir())

    def test_collect_publishes_the_receipt_last_and_only_after_the_verifier_accepts_it(self):
        with tempfile.TemporaryDirectory() as directory:
            self.collect(directory)
            self.assertEqual(self.listing(directory),
                             [gate.EVIDENCE_NAME, "corpus-receipt.json", "manifest.json", "payload.tar.gz"])
            for name in (gate.EVIDENCE_NAME, "corpus-receipt.json"):
                self.assertEqual((Path(directory) / name).stat().st_mode & 0o777, 0o600)

    def test_collect_leaves_nothing_behind_when_github_disagrees_or_the_receipt_exists(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                self.collect(directory, self.record_for("0" * 64, "0" * 64))
            self.assertEqual(self.listing(directory), ["manifest.json", "payload.tar.gz"])
            (Path(directory) / "corpus-receipt.json").write_text("keep")
            with self.assertRaises(FileExistsError):
                self.collect(directory)
            self.assertEqual((Path(directory) / "corpus-receipt.json").read_text(), "keep")
            self.assertEqual(self.listing(directory), ["corpus-receipt.json", "manifest.json", "payload.tar.gz"])

    def test_collect_refuses_a_stale_evidence_file_and_an_output_elsewhere_without_touching_anything(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / gate.EVIDENCE_NAME).write_text("stale")
            with self.assertRaisesRegex(ValueError, "already exists"):
                self.collect(directory)
            self.assertEqual((Path(directory) / gate.EVIDENCE_NAME).read_text(), "stale")
            self.assertEqual(self.listing(directory), [gate.EVIDENCE_NAME, "manifest.json", "payload.tar.gz"])
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as elsewhere:
            with patch.object(gate, "validate_manifest", return_value={}):
                manifest = Path(directory) / "manifest.json"
                manifest.write_text(json.dumps(self.manifest))
                args = type("Args", (), {"manifest": str(manifest), "bundle": str(manifest), "run_id": 7,
                                         "output": str(Path(elsewhere) / "corpus-receipt.json")})()
                with self.assertRaisesRegex(ValueError, "beside its original manifest"):
                    gate.collect_actions(args, lambda *a, **k: None)
            self.assertEqual(self.listing(elsewhere), [])

    def test_a_runpod_manifest_still_needs_the_native_unprivileged_context(self):
        runpod = {"execution_kind": "runpod-source"}
        with patch.dict(os.environ, {"RUNPOD_RUN": "1"}, clear=True), patch.object(gate.os, "geteuid", return_value=1000):
            self.assertIsNone(gate.execution_context(runpod))
        for environment, euid in (({}, 1000), ({"RUNPOD_RUN": "1"}, 0)):
            with patch.dict(os.environ, environment, clear=True), patch.object(gate.os, "geteuid", return_value=euid), \
                    self.assertRaises(ValueError):
                gate.execution_context(runpod)

    def receipt_file(self, directory, receipt):
        manifest = Path(directory) / "manifest.json"
        manifest.write_text(json.dumps(self.manifest))
        path = Path(directory) / "corpus-receipt.json"
        path.write_text(json.dumps({"schema": gate.RECEIPT_SCHEMA, "manifest_sha256": gate.file_digest(manifest),
                                    "bundle_sha256": "b" * 64, **receipt}))
        for item in (manifest, path):
            item.chmod(0o600)
        return path

    def test_a_receipt_must_carry_exactly_one_kind_of_execution_evidence(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(gate, "validate_manifest", return_value={}):
            for receipt in ({}, {"native": {}, "actions": {}}):
                with self.subTest(receipt=receipt), self.assertRaisesRegex(ValueError, "exactly one"):
                    gate.evidence(self.receipt_file(directory, receipt))

    def test_actions_and_runpod_evidence_cannot_be_collected_or_validated_as_each_other(self):
        with self.assertRaisesRegex(ValueError, "RunPod"):
            gate.validate_native({"native": {}, "manifest_sha256": "a" * 64, "bundle_sha256": "b" * 64}, self.manifest)
        with tempfile.TemporaryDirectory() as directory, patch.object(gate, "validate_manifest", return_value={}):
            self.receipt_file(directory, {})
            args = type("Args", (), {"manifest": str(Path(directory) / "manifest.json")})()
            with self.assertRaisesRegex(ValueError, "RunPod"):
                gate.collect(args, lambda *a, **k: None)

    def test_an_actions_manifest_needs_a_well_formed_target(self):
        with self.assertRaisesRegex(ValueError, "Actions target"):
            gate.validate_manifest({"schema": gate.SCHEMA, "execution_kind": "actions-source",
                                    "actions": {"repository": "x"}})

    def test_gh_runs_against_github_com_without_redirecting_environment_and_says_why_it_failed(self):
        calls = []

        def run(command, **kwargs):
            calls.append((command, kwargs["env"]))
            return type("Process", (), {"returncode": 1, "stdout": b"", "stderr": b"gh: Not Found (HTTP 404)\n"})()

        redirect = {"GH_HOST": "evil.example", "GH_ENTERPRISE_TOKEN": "t", "GH_CONFIG_DIR": "/tmp/x",
                    "XDG_CONFIG_HOME": "/tmp/y", "SSL_CERT_FILE": "/x", "HOME": "/tmp/z", "PATH": os.environ["PATH"]}
        with patch.dict(os.environ, redirect), patch.object(gate.subprocess, "run", side_effect=run), \
                self.assertRaisesRegex(ValueError, "404"):
            gate.github_bytes("repos/o/r/actions/runs/1", "--allow-escape-sequences")
        command, env = calls[0]
        self.assertEqual(command, ["gh", "api", "--hostname", "github.com", "--allow-escape-sequences",
                                   "repos/o/r/actions/runs/1"])
        self.assertEqual(set(env) & {"GH_HOST", "GH_ENTERPRISE_TOKEN", "GH_CONFIG_DIR", "XDG_CONFIG_HOME",
                                     "SSL_CERT_FILE"}, set())
        self.assertEqual(env["HOME"], pwd.getpwuid(os.getuid()).pw_dir)
        self.assertEqual(env["PATH"], os.environ["PATH"])


class RunnerEnvironmentTests(unittest.TestCase):
    def test_host_credentials_and_reachable_default_endpoints_are_not_inherited(self):
        captured = []

        def run(command, **kwargs):
            captured.append(kwargs["env"])
            name = Path(command[-1]).stem
            output = "ИТОГ: 469/469\n" if name == "run_corpus" else "ДИАЛОГИ: 195/195\n"
            return type("Process", (), {"returncode": 0, "stdout": output, "stderr": ""})()

        with patch.dict(os.environ, {"HA_TOKEN": "never-copy", "ASR_CORRECT": "off"}), \
                patch.object(gate.subprocess, "run", run):
            gate.run_modes(Path("/payload"), Path("/runtime/node"), "on", lambda *a, **k: None)
        self.assertEqual(len(captured), 4)
        for env in captured:
            self.assertNotIn("HA_TOKEN", env)
            self.assertNotIn("ASR_CORRECT", env)
            self.assertEqual(env["NODE_ENV"], "production")
            self.assertEqual(env["TSX_DISABLE_CACHE"], "1")
            self.assertEqual(env["NODE_OPTIONS"], "--no-global-search-paths")
            self.assertEqual(env["AISIS_CORPUS_PYTHON"], str(Path(sys.executable).resolve()))
            self.assertEqual(env["AISIS_CORPUS_ADAPTER_DIR"], "/payload/verification/adapter")
            self.assertEqual(env["AISIS_ADAPTER_MUSIC_URL"], "http://127.0.0.1:9/music/play")
            self.assertEqual(env["AISIS_ADAPTER_LAYA_URL"], "http://127.0.0.1:9/laya")
            self.assertEqual(env["AISIS_ADAPTER_ASR_URL"], "http://127.0.0.1:9/asr/correct")
            self.assertEqual(env["AISIS_ADAPTER_INTENT_URL"], "http://127.0.0.1:9/intent/decide")
            self.assertEqual(env["AISIS_SETTINGS_URL"], "http://127.0.0.1:9/api/settings")


class ContainerBoundaryTests(unittest.TestCase):
    def test_existing_fillers_and_state_mounts_remain_compatible(self):
        gate.verify_mounts([{"Destination": "/src/fillers"}, {"Destination": "/state"}])
        for path in ("/", "/src", "/src/backend", "/src/fillers/other", "/node_modules", "/pnpm-workspace.yaml"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "mount"):
                gate.verify_mounts([{"Destination": path}])

    def test_source_parent_mount_including_root_is_rejected_before_exec(self):
        data = {"State": {"Running": True}, "Image": "candidate", "Mounts": [{"Destination": "/"}]}
        with patch.object(gate, "command_json", return_value=[data]), \
                patch.object(gate, "verify_image"), patch.object(gate.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "mount"):
                gate.verify_container({}, "aisis-quasar-stage-blue")
            run.assert_not_called()


class DependencyInspectionTests(unittest.TestCase):
    """Run only the metadata inspector against inert temporary files in CI."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.package = self.root / "package"
        self.package.mkdir()
        (self.package / "index.js").write_bytes(b"unchanged")
        self.want = {"type": "file", "mode": 0o644, "bytes": 9, "sha256": gate.digest(b"unchanged")}
        (self.package / "index.js").chmod(0o644)
        self.spec = {"entries": {str(self.package / "index.js").lstrip("/"): self.want},
                     "packages": [{"root": str(self.package), "entries": [{"path": "index.js"}]}],
                     "excluded": [], "sources": []}

    # Every inspection hashes the whole node binary (CONTAINER_CHECK reports node_sha256, ~150 MB), so its cost is the machine's disk and
    # CPU contention, not the check's logic: ~0.15 s idle, 7 s when 32 runs share one core (measured), and once more than 5 s on a shared CI
    # runner whose page cache was cold. The bound only separates "finishes" from "hangs"; production's own call allows 45 s.
    INSPECT_TIMEOUT_S = 45

    def inspect(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "CI must provide the existing Node test runtime")
        return subprocess.run([node, "-e", gate.CONTAINER_CHECK], input=json.dumps(self.spec),
                              env={"PATH": os.environ.get("PATH", ""), "HOME": str(self.root)},
                              capture_output=True, text=True, timeout=self.INSPECT_TIMEOUT_S)

    def test_positive_declared_package_and_explicit_mode(self):
        result = self.inspect()
        self.assertEqual(result.returncode, 0, result.stderr)
        # Missing mode must stay missing, never masquerade as stage 'off'.
        self.assertIsNone(json.loads(result.stdout)["grammar_hook"])

    def test_undeclared_nested_dependency_fails_even_when_original_files_match(self):
        hidden = self.package / "node_modules/long"
        hidden.mkdir(parents=True)
        (hidden / "index.js").write_bytes(b"shadow")
        self.assertNotEqual(self.inspect().returncode, 0)

    def test_symlinked_package_root_is_not_a_matching_dependency(self):
        alias = self.root / "alias"
        alias.symlink_to(self.package, target_is_directory=True)
        self.spec["packages"][0]["root"] = str(alias)
        self.spec["entries"] = {str(alias / "index.js").lstrip("/"): self.want}
        self.assertNotEqual(self.inspect().returncode, 0)

    def test_only_the_declared_generated_shim_is_allowed(self):
        shim = self.package / "node_modules/.bin/esbuild"
        shim.parent.mkdir(parents=True)
        shim.write_bytes(b"not executed")
        self.spec["excluded"] = [{"path": str(shim), "bytes": 12, "sha256": gate.digest(b"not executed")}]
        self.assertEqual(self.inspect().returncode, 0)
        shim.write_bytes(b"changed shim")
        self.assertNotEqual(self.inspect().returncode, 0)

    def test_source_ancestor_cannot_supply_an_undeclared_dependency(self):
        source = self.root / "source/code.js"
        source.parent.mkdir()
        source.write_bytes(b"unchanged")
        source.chmod(0o644)
        self.spec["entries"][str(source).lstrip("/")] = self.want
        self.spec["sources"] = [str(source)]
        self.assertEqual(self.inspect().returncode, 0)
        (source.parent / "node_modules").mkdir()
        self.assertNotEqual(self.inspect().returncode, 0)

    def test_source_ancestor_cannot_change_module_or_typescript_configuration(self):
        source = self.root / "source/code.js"
        source.parent.mkdir()
        source.write_bytes(b"unchanged")
        source.chmod(0o644)
        self.spec["entries"][str(source).lstrip("/")] = self.want
        self.spec["sources"] = [str(source)]
        self.assertEqual(self.inspect().returncode, 0)
        for name in ("package.json", "tsconfig.json"):
            with self.subTest(name=name):
                config = source.parent / name
                config.write_text("{}")
                self.assertNotEqual(self.inspect().returncode, 0)
                config.unlink()


class DeploymentIntegrationTests(unittest.TestCase):
    def test_missing_evidence_aborts_before_creating_deployment_state(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "state"
            env = {**os.environ, "AISIS_BG_STATE": str(state)}
            env.pop("AISIS_CORPUS_RECEIPT", None)
            process = subprocess.run(
                ["bash", str(HERE.parent / "bluegreen/deploy.sh"), "deploy",
                 "--image", "sha256:" + "1" * 64],
                env=env, capture_output=True, text=True, timeout=5,
            )
            self.assertNotEqual(process.returncode, 0)
            self.assertIn("corpus-receipt", process.stderr)
            self.assertFalse(state.exists())

    def test_missing_receipt_cannot_fall_back_to_a_build_or_service_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "state"
            process = subprocess.run(
                ["bash", str(HERE.parent / "bluegreen/deploy.sh"), "deploy",
                 "--image", "sha256:" + "1" * 64,
                 "--corpus-receipt", str(Path(directory) / "missing.json")],
                env={**os.environ, "AISIS_BG_STATE": str(state)},
                capture_output=True, text=True, timeout=5,
            )
            self.assertNotEqual(process.returncode, 0)
            self.assertIn("no containers changed", process.stderr)
            self.assertFalse(state.exists())


class ResultIdentityTests(unittest.TestCase):
    def test_copied_success_cannot_change_the_exact_execution_identity(self):
        result = {
            "schema": "aisis-corpus-result/v1", "execution_kind": "runpod-source",
            "image_executed_remote": False, "manifest_sha256": "a" * 64,
            "bundle_sha256": "b" * 64, "runner_sha256": "c" * 64,
            "node_sha256": gate.NODE_SHA,
            "test_runtime_inputs": gate.TEST_RUNTIME_INPUTS,
            "python_runtime": {"implementation": "CPython", "version": "3.12.0",
                               "executable": "/usr/bin/python3.12", "binary_sha256": "e" * 64},
            "modes": [{"name": name, "grammar_hook": grammar,
                       "corpus": {"exit_code": 0, "passed": 469, "total": 469},
                       "dialogs": {"exit_code": 0, "passed": 195, "total": 195}}
                      for name, grammar in (("stage", "off"), ("prod", "on"))],
        }
        raw = ("AISIS_CORPUS_RESULT_V1=" + json.dumps(result) + "\n").encode()
        self.assertEqual(gate.marked_result(raw, "a" * 64, "b" * 64, "c" * 64, "on")["modes"][1]["name"], "prod")
        for field in ("manifest_sha256", "bundle_sha256", "runner_sha256", "node_sha256", "test_runtime_inputs"):
            changed = {**result, field: "d" * 64}
            data = ("AISIS_CORPUS_RESULT_V1=" + json.dumps(changed) + "\n").encode()
            with self.subTest(field=field), self.assertRaises(ValueError):
                gate.marked_result(data, "a" * 64, "b" * 64, "c" * 64, "on")

    def test_actual_python_identity_is_required_in_native_evidence(self):
        valid = {"implementation": "CPython", "version": "3.12.0",
                 "executable": "/usr/bin/python3.12", "binary_sha256": "e" * 64}
        gate.validate_python_runtime(valid)
        invalid = [None, {}, {**valid, "version": "3.10.0"},
                   {**valid, "executable": "python3"}, {**valid, "binary_sha256": None}]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                gate.validate_python_runtime(value)


class SourceClosureTests(unittest.TestCase):
    def manifest(self, paths):
        provider_hash = "a" * 64
        files = [{"path": path, "sha256": provider_hash, "bytes": 1, "mode": 0o644} for path in sorted(paths)]
        shims = ["/node_modules/.pnpm/tsx/node_modules/.bin/esbuild",
                 "/node_modules/.pnpm/esbuild/node_modules/.bin/esbuild"]
        return {"baseline_image": "image", "overlay_revision": {"commit": "c" * 40, "tree": "d" * 40},
                "fixtures": [{"name": name, "sha256": checksum} for name, checksum in gate.FIXTURES.items()],
                "inventory": {"schema": "aisis-candidate-source-metadata/v1", "forbidden_paths": [],
                              "baseline_image_id": "image", "maintained_overlay_merge": "c" * 40,
                              "maintained_overlay_tree": "d" * 40, "source_files": files,
                              "provider_postimage_sha256": provider_hash, "packages": [], "links": [],
                              "excluded_package_paths": [{"path": path, "sha256": "b" * 64, "bytes": 1}
                                                         for path in shims]}}

    def validate(self, paths):
        roots = {"tsx": "/node_modules/.pnpm/tsx", "esbuild": "/node_modules/.pnpm/esbuild"}
        with patch.object(gate, "validate_package_roots", return_value=roots), \
                patch.object(gate, "validate_links"):
            gate.validate_inventory(self.manifest(paths))

    def test_negation_module_is_part_of_the_declared_source_closure(self):
        self.assertIn("/src/backend/negation.ts", gate.SOURCE_PATHS)
        self.validate(gate.SOURCE_PATHS)

    def test_connection_module_is_part_of_the_declared_source_closure(self):
        self.assertIn("/src/backend/ha-connection.ts", gate.SOURCE_PATHS)
        self.validate(gate.SOURCE_PATHS)

    def test_an_image_without_or_with_an_extra_source_file_is_rejected(self):
        for paths in (gate.SOURCE_PATHS - {"/src/backend/negation.ts"}, gate.SOURCE_PATHS - {"/src/backend/ha-connection.ts"},
                      gate.SOURCE_PATHS | {"/src/backend/not-declared.ts"}):
            with self.subTest(count=len(paths)), self.assertRaisesRegex(ValueError, "source closure differs"):
                self.validate(paths)


if __name__ == "__main__":
    unittest.main()
