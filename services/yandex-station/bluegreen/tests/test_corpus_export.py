"""Synthetic exporter confinement and exact runtime transport contracts.

Inventory fixtures use real tsx 4.21.0/get-tsconfig 4.14.0 dependencies installed on
CI/RunPod, addressed by CORPUS_TEST_VENDOR (defaults to bluegreen/node_modules).
"""
from pathlib import Path
import importlib.util
import hashlib
import re
import sys
import json
import shutil
import os
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

EXPORTER = Path(__file__).resolve().parents[1] / "prepare_corpus_bundle.py"
spec = importlib.util.spec_from_file_location("corpus_export_under_test", EXPORTER)
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)
runner_spec = importlib.util.spec_from_file_location("corpus_runpod_under_test", EXPORTER.parent / "corpus_runpod.py")
runner = importlib.util.module_from_spec(runner_spec)
runner_spec.loader.exec_module(runner)


class CorpusArchiveTests(unittest.TestCase):
    def test_real_vendor_hardlinks_remain_regular_and_declared_symlinks_remain_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vendor = root / "vendor"
            vendor.mkdir()
            (vendor / "a.d.cts").write_bytes(b"export interface Example {}\n")
            os.link(vendor / "a.d.cts", vendor / "a.d.mts")
            (vendor / "entry").symlink_to("a.d.cts")
            archive = root / "rootfs.tar.gz"
            actual_run = subprocess.run

            def container_tar(command, **kwargs):
                self.assertEqual(command[:5], ["docker", "exec", "-i", "candidate", "tar"])
                command = ["tar", *command[5:]]
                index = command.index("-C") + 1
                self.assertEqual(command[index], "/")
                command[index] = str(root)
                return actual_run(command, **kwargs)

            with patch.object(exporter.subprocess, "run", side_effect=container_tar):
                exporter.export_archive(
                    "candidate", ["/vendor/a.d.cts", "/vendor/a.d.mts", "/vendor/entry"], archive
                )
            with tarfile.open(archive, "r:gz") as packed:
                members = {member.name: member for member in packed.getmembers()}
                self.assertEqual(set(members), {"vendor/a.d.cts", "vendor/a.d.mts", "vendor/entry"})
                for name in ["vendor/a.d.cts", "vendor/a.d.mts"]:
                    self.assertTrue(members[name].isfile(), "declared regular path must contain bytes")
                    self.assertEqual(packed.extractfile(members[name]).read(), b"export interface Example {}\n")
                    self.assertEqual((members[name].mtime, members[name].uid, members[name].gid), (0, 0, 0))
                self.assertTrue(members["vendor/entry"].issym())
                self.assertEqual(members["vendor/entry"].linkname, "a.d.cts")


class CorpusInventoryTests(unittest.TestCase):
    """Run the real inventory against synthetic trees, with only absolute roots relocated."""
    def setUp(self):
        self.vendor = Path(os.environ.get("CORPUS_TEST_VENDOR", EXPORTER.parent / "node_modules")).resolve()
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.write("src/backend/ha-intents.ts", "export const intent = 1;")
        self.write("src/backend/corpus/run_corpus.mts", "")
        self.write("src/backend/corpus/run_dialogs.mts", "")
        self.write("src/backend/corpus/intents-ru.jsonl", '{}\n')
        self.write("package.json", '{}')
        self.write("tsconfig.json", '{}')
        self.write("usr/local/bin/node", "synthetic executable")
        for name in ["tsx", "tslog", "protobufjs"]:
            self.package(name)
        vendor = self.vendor
        for name in ["tsx", "get-tsconfig", "resolve-pkg-maps", "esbuild", "@esbuild"]:
            shutil.copytree(vendor / name, self.root / "node_modules" / name, dirs_exist_ok=True)
        self.package("tsx", dependencies={"get-tsconfig": "4.14.0", "esbuild": "0.27.7"})
        self.write("node_modules/tsx/cli.js", "")
        self.link("node_modules/.bin/tsx", "../tsx/dist/cli.mjs")

    def write(self, name, content):
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)

    def link(self, name, target):
        link = self.root / name
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target)

    def package(self, name, directory=None, **info):
        if name == "tsx":
            info = {"bin": {"tsx": "dist/cli.mjs"}, **info}
        if name == "esbuild":
            vendor = self.vendor
            target = self.root / "node_modules" / (directory or name)
            shutil.copytree(vendor / name, target, dirs_exist_ok=True)
            metadata = json.loads((vendor / name / "package.json").read_text())
            (target / "package.json").write_text(json.dumps({**metadata,"version":"1.0.0",**info}))
            return
        self.write("node_modules/" + (directory or name) + "/package.json",
                   json.dumps({"name": name, "version": "1.0.0", "main": "index.js", **info}))
        self.write("node_modules/" + (directory or name) + "/index.js", "")

    def relocated_script(self):
        script = (EXPORTER.parent / "inspect_corpus_inputs.cjs").read_text()
        # Segment searches are relative to the complete path, not filesystem roots.
        segment_search = "root.lastIndexOf('/node_modules/') + '/node_modules'.length"
        script = script.replace(segment_search, "CORPUS_MODULE_SEGMENT_SEARCH")
        manifest_suffix = "name + '/package.json'"
        script = script.replace(manifest_suffix, "name + CORPUS_PACKAGE_MANIFEST_SUFFIX")
        for absolute in ["/src/", "/node_modules/", "/package.json", "/tsconfig.json", "/usr/local/bin/node"]:
            script = script.replace(absolute, str(self.root) + absolute)
        return script.replace("CORPUS_MODULE_SEGMENT_SEARCH", segment_search).replace(
            "name + CORPUS_PACKAGE_MANIFEST_SUFFIX", manifest_suffix)

    def inspect(self):
        return subprocess.run(["node", "-e", self.relocated_script()], capture_output=True, text=True, timeout=15)

    def inventory(self):
        result = self.inspect()
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_side_effect_import_inventories_typescript_collision(self):
        self.write("src/backend/ha-intents.ts", "import './helper.js';")
        self.write("src/backend/helper.js", "export const value = 1;")
        self.write("src/backend/helper.ts", "export const value = 2;")
        inventory = self.inventory()
        self.assertIn(str(self.root / "src/backend/helper.ts"), inventory["file_sha256"])

    def test_actual_tsx_prefers_typescript_collision(self):
        self.write("package.json", '{"type":"module"}')
        self.write("src/backend/ha-intents.ts", "import value from './helper.js';")
        self.write("src/backend/helper.js", "export default 'javascript';")
        self.write("src/backend/helper.ts", "export default 'typescript';")
        self.write("src/backend/corpus/resolve.mts", "import value from '../helper.js'; console.log(value);")
        result = subprocess.run(["node", str(self.root / "node_modules/.bin/tsx"),
                                 str(self.root / "src/backend/corpus/resolve.mts")],
                                capture_output=True, text=True, timeout=15, cwd=self.root)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "typescript")
        self.assertIn(str(self.root / "src/backend/helper.ts"), self.inventory()["file_sha256"])

    def test_js_specifier_inventories_typescript_collision(self):
        self.write("src/backend/ha-intents.ts", "import value from './helper.js';")
        self.write("src/backend/helper.js", "export default 1;")
        self.write("src/backend/helper.ts", "export default 2;")
        before = self.inventory()
        selected = str(self.root / "src/backend/helper.ts")
        self.assertIn(selected, before["file_sha256"], "tsx prefers adjacent TypeScript for .js imports")
        self.write("src/backend/helper.ts", "export default 3;")
        self.assertNotEqual(exporter.stable_digest(before), exporter.stable_digest(self.inventory()))

    def test_private_directory_symlink_is_rejected(self):
        self.write("src/runtime/config.json", '{"synthetic": true}')
        self.link("src/backend/assets", "../runtime")
        self.write("src/backend/ha-intents.ts", "import config from './assets/config.json';")
        result = self.inspect()
        self.assertNotEqual(result.returncode, 0, "private directory alias must fail before export")
        self.assertIn("source_not_allowlisted", result.stderr)

    def test_private_alias_aborts_before_packaging(self):
        self.write("src/runtime/config.json", '{"synthetic":true}')
        self.link("src/backend/assets", "../runtime")
        self.write("src/backend/ha-intents.ts", "import config from './assets/config.json';")
        actual_run = subprocess.run
        def synthetic_container(command, **kwargs):
            self.assertEqual(command[:4], ["docker", "exec", "candidate", "/usr/local/bin/node"])
            self.assertEqual(command[5], (EXPORTER.parent / "inspect_corpus_inputs.cjs").read_text())
            result = actual_run(["node", "-e", self.relocated_script()], **kwargs)
            if result.returncode == 0:
                inventory = json.loads(result.stdout)
                for field in ["file_sha256", "file_size", "file_mode", "symlinks"]:
                    inventory[field] = {"/" + Path(name).relative_to(self.root).as_posix(): value
                                        for name, value in inventory[field].items()}
                result.stdout = json.dumps(inventory)
            return result
        output = self.root / "forbidden-bundle"
        with patch.object(exporter, "inspect_image", return_value="sha256:" + "1" * 64), \
             patch.object(exporter.subprocess, "run", side_effect=synthetic_container), \
             patch.object(exporter, "export_archive", side_effect=AssertionError("private_alias_reached_packaging")) as archive:
            with self.assertRaisesRegex(RuntimeError, "candidate_runtime_inventory_failed"):
                exporter.prepare_corpus_bundle("candidate", self.root / "src/backend/corpus", output)
            archive.assert_not_called()
        self.assertFalse(output.exists())

    def test_allowed_directory_alias_materializes_same_bytes(self):
        self.write("src/shared/config.json", '{"synthetic": true}')
        self.link("src/backend/assets", "../shared")
        self.write("src/backend/ha-intents.ts", "import config from './assets/config.json';")
        inventory = self.inventory()
        self.assertIn(str(self.root / "src/shared/config.json"), inventory["file_sha256"])
        self.assertIn(str(self.root / "src/backend/assets"), inventory["symlinks"])
        self.assertEqual(inventory["symlinks"][str(self.root / "src/backend/assets")], "../shared")

    def test_allowed_source_directory_link_keeps_relative_imports(self):
        self.link("src/backend/assets", "../shared")
        self.write("src/backend/ha-intents.ts", "import helper from './assets/helper';")
        self.write("src/shared/helper.ts", "export {default} from './value';")
        self.write("src/shared/value.ts", "export default 1;")
        inventory = self.inventory()
        self.assertIn(str(self.root / "src/shared/value.ts"), inventory["file_sha256"])
        self.assertIn(str(self.root / "src/backend/assets"), inventory["symlinks"])
        self.assertEqual(inventory["symlinks"][str(self.root / "src/backend/assets")], "../shared")
        self.assert_config_parity(require_strict=False)

    def test_nested_dependency_preserves_shadowed_version(self):
        self.package("tsx", dependencies={"esbuild": "1.0.0"})
        self.package("esbuild", directory="tsx/node_modules/esbuild")
        self.package("esbuild", version="2.0.0")
        inventory = self.inventory()
        dependency = next(p for p in inventory["packages"] if p["name"] == "esbuild")
        self.assertEqual(dependency["version"], "1.0.0")
        self.assertEqual(dependency["path"], str(self.root / "node_modules/tsx/node_modules/esbuild"))

    def test_nested_dependency_uses_node_resolution(self):
        self.package("tsx", dependencies={"esbuild": "1.0.0"})
        self.package("esbuild", directory="tsx/node_modules/esbuild")
        inventory = self.inventory()
        tsx = next(p for p in inventory["packages"] if p["name"] == "tsx")
        self.assertEqual(tsx["dependencies"]["esbuild"], str(self.root / "node_modules/tsx/node_modules/esbuild"))

    def test_inherited_config_is_hashed_and_changes_digest(self):
        self.package("@bksp/style-guide", dependencies={"config-base": "1.0.0"})
        self.package("config-base")
        self.write("node_modules/config-base/tsconfig.json", '{"compilerOptions":{"strict":true}}')
        self.write("node_modules/@bksp/style-guide/typescript.json", '{"extends":"config-base/tsconfig.json"}')
        self.write("tsconfig.json", '{"extends":"@bksp/style-guide/typescript"}')
        before = self.inventory()
        inherited = str(self.root / "node_modules/config-base/tsconfig.json")
        self.assertIn(inherited, before["file_sha256"])
        self.write("node_modules/config-base/tsconfig.json", '{"compilerOptions":{"strict":false}}')
        after = self.inventory()
        self.assertNotEqual(exporter.stable_digest(before), exporter.stable_digest(after))
        self.assertNotEqual(before["file_sha256"][inherited], after["file_sha256"][inherited])

    def test_source_file_link_includes_target_bytes(self):
        self.write("src/shared/helper.ts", "export {default} from './value';")
        self.write("src/shared/value.ts", "export default 1;")
        self.link("src/backend/helper.ts", "../shared/helper.ts")
        self.write("src/backend/ha-intents.ts", "import helper from './helper';")
        inventory = self.inventory()
        self.assertIn(str(self.root / "src/shared/helper.ts"), inventory["file_sha256"])
        self.assertIn(str(self.root / "src/shared/value.ts"), inventory["file_sha256"])
        self.assertIn(str(self.root / "src/backend/helper.ts"), inventory["symlinks"])

    def test_external_directory_alias_fails_closed(self):
        self.write("outside/config.json", '{}')
        self.link("src/backend/assets", "../../outside")
        self.write("src/backend/ha-intents.ts", "import config from './assets/config.json';")
        self.assertNotEqual(self.inspect().returncode, 0)

    def test_private_file_alias_fails_closed(self):
        self.write("src/runtime/config.json", '{}')
        self.link("src/backend/config.json", "../runtime/config.json")
        self.write("src/backend/ha-intents.ts", "import config from './config.json';")
        self.assertNotEqual(self.inspect().returncode, 0)

    def test_hoisted_dependency_uses_node_resolution(self):
        self.package("tsx", dependencies={"esbuild": "1.0.0"})
        self.package("esbuild")
        inventory = self.inventory()
        tsx = next(p for p in inventory["packages"] if p["name"] == "tsx")
        self.assertEqual(tsx["dependencies"]["esbuild"], str(self.root / "node_modules/esbuild"))

    def test_symlinked_nested_dependency_is_preserved(self):
        self.package("tsx", dependencies={"esbuild": "1.0.0"})
        self.package("esbuild", directory=".store/esbuild")
        self.link("node_modules/tsx/node_modules/esbuild", "../../.store/esbuild")
        inventory = self.inventory()
        self.assertIn(str(self.root / "node_modules/tsx/node_modules/esbuild"), inventory["symlinks"])

    def test_pnpm_inherited_configuration_matches_materialized_inventory(self):
        self.package("@bksp/style-guide", directory=".store/style-guide", exports={"./typescript": "./typescript.json"})
        self.write("node_modules/.store/style-guide/typescript.json", '{"compilerOptions":{"strict":true}}')
        self.link("node_modules/@bksp/style-guide", "../.store/style-guide")
        self.write("tsconfig.json", '{"extends":"@bksp/style-guide/typescript"}')
        self.assert_config_parity()

    def test_inherited_configuration_matches_materialized_inventory(self):
        self.package("@bksp/style-guide", exports={"./typescript": "./typescript.json"})
        self.write("node_modules/@bksp/style-guide/typescript.json",
                   '// JSONC from the real loader resolver\n{"compilerOptions":{"strict":true,},}')
        self.write("tsconfig.json", '{"extends":["@bksp/style-guide/typescript"]}')
        self.assert_config_parity()

    def materialize(self, inventory=None):
        inventory = inventory or self.inventory()
        bundle_directory = tempfile.TemporaryDirectory(prefix="corpus-isolated-bundle-")
        self.addCleanup(bundle_directory.cleanup)
        bundle = Path(bundle_directory.name)
        source = {"schema": "aisis-corpus-input-v1", "image_id": "sha256:" + "1" * 64, **inventory}
        for field in ["file_sha256", "file_size", "file_mode", "symlinks"]:
            source[field] = {"/" + Path(name).relative_to(self.root).as_posix(): value
                             for name, value in source[field].items()}
        actual_run = subprocess.run
        def synthetic_container_tar(command, **kwargs):
            self.assertEqual(command[:5], ["docker", "exec", "-i", "candidate", "tar"])
            command = ["tar", *command[5:]]
            command[command.index("-C") + 1] = str(self.root)
            return actual_run(command, **kwargs)
        archive = self.root / ("synthetic-rootfs-" + bundle.name + ".tar.gz")
        with patch.object(exporter.subprocess, "run", side_effect=synthetic_container_tar):
            exporter.export_archive("candidate", sorted(set(source["file_sha256"]) | set(source["symlinks"])), archive)
        with tarfile.open(archive, "r:gz") as packed:
            runner.materialize_members(packed, runner.checked_members(packed, source), source, bundle)
        runner.verify_files(bundle, source)
        return bundle

    def assert_config_parity(self, require_strict=True):
        bundle = self.materialize()
        def parse(root):
            result = subprocess.run(["node", "-e",
                "console.log(JSON.stringify(require(process.argv[1]).parseTsconfig(process.argv[2])))",
                str(root / "node_modules/get-tsconfig"), str(root / "tsconfig.json")],
                capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        expected = parse(self.root)
        if require_strict:
            self.assertTrue(expected["compilerOptions"]["strict"])
        if (self.root / "src/backend/assets").is_symlink():
            self.assertTrue((bundle / "src/backend/assets").is_symlink())
            self.assertEqual((bundle / "src/backend/assets").resolve(), bundle / "src/shared")
        self.assertEqual(parse(bundle), expected)

    def test_private_inherited_config_fails_closed(self):
        self.write("src/runtime/config.json", '{"compilerOptions":{"strict":true}}')
        self.link("src/backend/assets", "../runtime")
        self.write("tsconfig.json", '{"extends":"./src/backend/assets/config.json"}')
        self.assertNotEqual(self.inspect().returncode, 0)

    def test_missing_inherited_config_fails_closed(self):
        self.write("tsconfig.json", '{"extends":"@bksp/missing/typescript"}')
        self.assertNotEqual(self.inspect().returncode, 0)


    def execute(self, root, relative):
        node = root / "usr/local/bin/node"
        executable = str(node) if os.access(node, os.X_OK) else "node"
        cli = root / "node_modules/.bin/tsx"
        command = [executable, str(cli), str(root / relative)]
        if cli.read_bytes().startswith(b"#!/bin/sh\n"):
            command = [str(cli), str(root / relative)]
        environment = os.environ.copy()
        environment.pop("NODE_PATH", None)
        if executable != "node":
            environment["PATH"] = str(node.parent) + ":/usr/bin:/bin"
        result = subprocess.run(command, env=environment,
                                capture_output=True, text=True, timeout=15, cwd=root)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_sparse_directory_alias_excludes_unreferenced_siblings(self):
        self.write("src/backend/ha-intents.ts", "import './assets/helper.ts';")
        self.link("src/backend/assets", "../shared")
        self.write("src/shared/helper.ts", "export const value = 1;")
        self.write("src/shared/.env", "SYNTHETIC_PRIVATE=not-a-real-secret")
        self.write("src/shared/unreferenced.txt", "unrelated bytes")
        inventory = self.inventory()
        bundle = self.materialize(inventory)
        for name in [".env", "unreferenced.txt"]:
            self.assertNotIn(str(self.root / "src/shared" / name), inventory["file_sha256"])
        self.assertFalse((bundle / "src/shared/.env").exists())
        self.assertEqual((bundle / "src/backend/assets/helper.ts").read_text(), "export const value = 1;")

    def test_importer_nearer_packages_fail_closed(self):
        for name in ["tslog", "protobufjs"]:
            with self.subTest(package=name):
                directory = self.root / "src/backend/node_modules" / name
                directory.mkdir(parents=True, exist_ok=True)
                (directory / "package.json").write_text(json.dumps({"name":name,"version":"shadow","main":"index.js"}))
                (directory / "index.js").write_text("module.exports = 'shadow';")
                specifier = name if name == "tslog" else name + "/minimal.js"
                (directory / "minimal.js").write_text("module.exports = 'shadow';")
                self.write("node_modules/protobufjs/minimal.js", "module.exports = 'global';")
                self.write("src/backend/ha-intents.ts", f"import value from '{specifier}'; console.log(value);")
                actual = subprocess.run(["node", "-e", "console.log(require('module').createRequire(process.argv[1]).resolve(process.argv[2]))",
                                         str(self.root / "src/backend/ha-intents.ts"), specifier],
                                        capture_output=True,text=True,timeout=15,check=True)
                self.assertIn(str(directory), actual.stdout)
                result = self.inspect()
                self.assertNotEqual(result.returncode, 0, "nearer source package must never be silently substituted")
                self.assertIn("vendor_outside_node_modules", result.stderr)

    def test_source_package_identity_changes_digest_and_roundtrips(self):
        self.write("package.json", '{"type":"module"}')
        self.write("src/backend/ha-intents.ts", "import value from 'tslog'; export const result = value;")
        self.write("node_modules/tslog/index.js", "module.exports = 'version-a';")
        self.write("src/backend/corpus/run_corpus.mts", "import {result} from '../ha-intents.ts'; console.log(result);")
        before = self.inventory()
        self.assertEqual(self.execute(self.root,"src/backend/corpus/run_corpus.mts"),"version-a")
        self.assertEqual(self.execute(self.materialize(before),"src/backend/corpus/run_corpus.mts"),"version-a")
        self.write("node_modules/tslog/index.js", "module.exports = 'version-b';")
        after = self.inventory()
        self.assertNotEqual(exporter.stable_digest(before),exporter.stable_digest(after))
        self.assertEqual(self.execute(self.materialize(after),"src/backend/corpus/run_corpus.mts"),"version-b")

    def test_enclosing_package_scope_is_hashed(self):
        self.write("src/backend/package.json", '{"type":"module"}')
        before = self.inventory()
        scope = str(self.root / "src/backend/package.json")
        self.assertIn(scope,before["file_sha256"])
        self.write("src/backend/package.json", '{"type":"commonjs"}')
        self.assertNotEqual(exporter.stable_digest(before),exporter.stable_digest(self.inventory()))

    def test_enclosing_package_scope_preserves_actual_tsx_semantics(self):
        self.write("package.json", '{"type":"commonjs"}')
        self.write("src/backend/package.json", '{"type":"module"}')
        self.write("src/backend/ha-intents.ts", "await Promise.resolve(); export const answer = 42;")
        self.write("src/backend/corpus/run_corpus.mts", "import {answer} from '../ha-intents.ts'; console.log(answer);")
        self.assertEqual(self.execute(self.root,"src/backend/corpus/run_corpus.mts"),"42")
        self.assertEqual(self.execute(self.materialize(),"src/backend/corpus/run_corpus.mts"),"42")

    def test_chained_file_alias_roundtrips(self):
        self.write("src/backend/ha-intents.ts", "import './first.ts';")
        self.link("src/backend/first.ts", "second.ts")
        self.link("src/backend/second.ts", "../shared/helper.ts")
        self.link("src/shared/helper.ts", "real.ts")
        self.write("src/shared/real.ts", "export const value = 42;")
        bundle = self.materialize()
        self.assertEqual((bundle/"src/backend/first.ts").read_text(),"export const value = 42;")
        for name in ["src/backend/first.ts","src/backend/second.ts","src/shared/helper.ts"]:
            self.assertTrue((bundle/name).is_symlink())

    def test_chained_directory_alias_roundtrips_sparsely(self):
        self.write("src/backend/ha-intents.ts", "import './assets/helper.ts';")
        self.link("src/backend/assets", "../middle")
        self.link("src/middle", "shared")
        self.write("src/shared/helper.ts", "export const value = 42;")
        self.write("src/shared/.env", "SYNTHETIC_PRIVATE=not-a-real-secret")
        bundle = self.materialize()
        self.assertEqual((bundle/"src/backend/assets/helper.ts").read_text(),"export const value = 42;")
        self.assertTrue((bundle/"src/middle").is_symlink())
        self.assertFalse((bundle/"src/shared/.env").exists())

    def test_link_cycles_and_private_intermediate_hops_fail_closed(self):
        self.write("src/backend/ha-intents.ts", "import './first.ts';")
        self.link("src/backend/first.ts", "second.ts")
        self.link("src/backend/second.ts", "first.ts")
        self.assertNotEqual(self.inspect().returncode,0)
        (self.root/"src/backend/second.ts").unlink()
        (self.root/"src/backend/second.ts").symlink_to("../runtime/bridge.ts")
        self.link("src/runtime/bridge.ts", "../shared/real.ts")
        self.write("src/shared/real.ts", "export const value = 1;")
        self.assertNotEqual(self.inspect().returncode,0)

    def test_parent_traversal_after_link_component_fails_closed(self):
        self.write("src/backend/ha-intents.ts", "import './first.ts';")
        self.write("src/shared/real.ts", "export const value = 'actual';")
        self.write("src/backend/real.ts", "export const value = 'unreferenced-decoy';")
        (self.root/"src/shared/subdir").mkdir()
        self.link("src/backend/pivot", "../shared/subdir")
        self.link("src/backend/first.ts", "pivot/../real.ts")
        self.assertEqual((self.root/"src/backend/first.ts").resolve(),self.root/"src/shared/real.ts")
        self.assertNotEqual(self.inspect().returncode,0,"do not normalize away a traversed symlink component")

    def test_both_runner_roots_traverse_local_runtime_dependencies(self):
        for name in ["run_corpus", "run_dialogs"]:
            self.write(f"src/backend/corpus/{name}.mts",f"import {{value}} from './{name}-helper.mts'; console.log(value);")
            self.write(f"src/backend/corpus/{name}-helper.mts",f"export const value = '{name}';")
        bundle = self.materialize()
        for name in ["run_corpus", "run_dialogs"]:
            self.assertEqual(self.execute(bundle,f"src/backend/corpus/{name}.mts"),name)

    def test_documentation_comments_and_strings_are_not_imports(self):
        self.write("src/backend/ha-intents.ts", """// Example only: import './ha.config.json';
/* require('not-a-runtime-dependency') */
const documentation = "import 'not-a-dependency'";
const template = `from './does-not-exist.ts'`;
const metadata = {module: "guide", require: "documentation"};
globalThis.fetch = globalThis.fetch;
export {documentation, template, metadata};
""")
        self.materialize()

    def test_real_static_dynamic_require_and_reexports_are_traversed(self):
        self.write("src/backend/ha-intents.ts", """import './side.ts';
export {value} from './exported.ts';
const required = require('./required.cjs');
export async function load() { return import('./dynamic.mts'); }
console.log(required);
""")
        for name in ["side.ts","exported.ts","dynamic.mts"]:
            self.write("src/backend/"+name,"export const value = 1;")
        self.write("src/backend/required.cjs","module.exports = 1;")
        inventory = self.inventory()
        for name in ["side.ts","exported.ts","dynamic.mts","required.cjs"]:
            self.assertIn(str(self.root/"src/backend"/name),inventory["file_sha256"])
        self.materialize(inventory)


    def test_vendor_link_to_source_cannot_recursively_collect_siblings(self):
        self.link("node_modules/tslog/assets", "../../src/shared")
        self.write("src/shared/.env", "SYNTHETIC_PRIVATE=fixture-only")
        self.write("src/shared/unreferenced.txt", "unrelated fixture")
        result = self.inspect()
        if result.returncode == 0:
            bundle = self.materialize(json.loads(result.stdout))
            self.assertFalse((bundle/"src/shared/.env").exists(), "vendor recursion exported a private source sibling")
        self.assertNotEqual(result.returncode, 0, "unsupported vendor-to-source traversal must fail before upload")

    def test_computed_import_fallback_must_not_certify_a_false_pass(self):
        self.write("package.json", '{"type":"module"}')
        self.write("src/backend/ha-intents.ts", "export const value = 1;")
        self.write("src/backend/corpus/hidden.mts", "export const passed = 0;")
        self.write("src/backend/corpus/run_corpus.mts", """const spec = './hidden.mts';
let passed = 1;
try { passed = (await import(spec)).passed; } catch {}
console.log(`ИТОГ: ${passed}/1`);
""")
        self.assertEqual(self.execute(self.root,"src/backend/corpus/run_corpus.mts"),"ИТОГ: 0/1")
        result = self.inspect()
        if result.returncode == 0:
            inventory = json.loads(result.stdout)
            self.assertEqual(self.execute(self.materialize(inventory),"src/backend/corpus/run_corpus.mts"),"ИТОГ: 1/1")
            self.write("src/backend/corpus/hidden.mts", "export const passed = 1;")
            self.assertEqual(exporter.stable_digest(inventory),exporter.stable_digest(self.inventory()))
        self.assertNotEqual(result.returncode,0,"computed import must fail before exporting a false-pass fallback")
        self.assertIn("unsupported_source_module_loading", result.stderr)

    def test_computed_require_and_loader_aliases_fail_closed(self):
        cases = [
            "const spec = './hidden.cjs'; require(spec);",
            "const load = globalThis['require']; load('./hidden.cjs');",
            "const load = process.getBuiltinModule('module').createRequire(import.meta.url); load('./hidden.cjs');",
            "eval(\"require('./hidden.cjs')\");",
            "new Function(\"return import('./hidden.cjs')\")();",
            "module.require('./hidden.cjs');",
            "const load = module.require; load('./hidden.cjs');",
            "const load = require; load('./hidden.cjs');",
            "const load = require; const spec = './hidden.cjs'; load(spec);",
            "import {createRequire} from 'node:module'; const require = createRequire(import.meta.url); require('./hidden.cjs');",
            "import * as module from 'node:module'; module.createRequire(import.meta.url)('./hidden.cjs');",
        ]
        self.write("src/backend/hidden.cjs", "module.exports = 42;")
        for source in cases:
            with self.subTest(source=source):
                self.write("src/backend/ha-intents.ts",source)
                result = self.inspect()
                self.assertNotEqual(result.returncode,0,"module loading outside the static contract must fail")
                self.assertIn("unsupported_source_module_loading", result.stderr)

    def test_literal_create_require_executes_but_is_explicitly_rejected(self):
        self.write("package.json", '{"type":"module"}')
        self.write("src/backend/ha-intents.ts", "export const value = 1;")
        self.write("src/backend/corpus/hidden.cjs", "module.exports = 42;")
        self.write("src/backend/corpus/run_corpus.mts", """import {createRequire} from 'node:module';
const require = createRequire(import.meta.url);
console.log(require('./hidden.cjs'));
""")
        self.assertEqual(self.execute(self.root,"src/backend/corpus/run_corpus.mts"),"42")
        result = self.inspect()
        if result.returncode == 0:
            inventory = json.loads(result.stdout)
            bundle = self.materialize(inventory)
            missing = subprocess.run(["node",str(bundle/"node_modules/.bin/tsx"),str(bundle/"src/backend/corpus/run_corpus.mts")],capture_output=True,text=True,timeout=15)
            self.assertNotEqual(missing.returncode,0)
        self.assertNotEqual(result.returncode,0,"createRequire must be rejected instead of dropping its literal dependency")
        self.assertIn("unsupported_source_module_loading", result.stderr)

    def test_valid_node_require_forms_do_not_resolve_virtual_packages(self):
        self.write("src/backend/ha-intents.ts", """export const available = typeof require !== 'undefined';
export const builtin = require.resolve('node:fs');
console.log(builtin);
""")
        self.write("src/backend/corpus/run_corpus.mts", "import '../ha-intents.ts';")
        self.assertEqual(self.execute(self.root, "src/backend/corpus/run_corpus.mts"), "node:fs")
        self.assertEqual(self.execute(self.materialize(), "src/backend/corpus/run_corpus.mts"), "node:fs")

    def test_genuine_missing_require_resolve_dependency_still_fails(self):
        self.write("src/backend/ha-intents.ts", "require.resolve('./missing.cjs');")
        self.assertNotEqual(self.inspect().returncode,0)

    def test_optional_external_symlink_is_not_absence(self):
        self.package("tslog",optionalDependencies={"fixture-optional":"1.0.0"})
        outside = tempfile.TemporaryDirectory(prefix="outside-optional-")
        self.addCleanup(outside.cleanup)
        target = Path(outside.name)
        (target/"package.json").write_text('{"name":"fixture-optional","main":"index.js"}')
        (target/"index.js").write_text("module.exports = 1;")
        self.link("node_modules/fixture-optional",str(target))
        self.assertNotEqual(self.inspect().returncode,0,"confinement errors are not missing optional packages")

    def test_optional_corruption_and_permission_errors_propagate(self):
        self.package("tslog", optionalDependencies={"fixture-optional":"1.0.0"})
        self.write("node_modules/fixture-optional/package.json", "{invalid-json")
        self.assertNotEqual(self.inspect().returncode, 0)
        self.write("node_modules/fixture-optional/package.json", '{"name":"fixture-optional","main":"index.js"}')
        self.write("node_modules/fixture-optional/index.js", "module.exports = 1;")
        manifest = self.root/"node_modules/fixture-optional/package.json"
        manifest.chmod(0)
        try:
            self.assertNotEqual(self.inspect().returncode, 0)
        finally:
            manifest.chmod(0o600)

    def test_literal_virtual_named_package_is_not_filtered(self):
        self.write("src/backend/ha-intents.ts", "import '<runtime>';")
        self.assertNotEqual(self.inspect().returncode, 0)

    def test_absent_platform_optional_is_recorded(self):
        self.package("tslog",optionalDependencies={"fixture-other-platform":"1.0.0"})
        inventory = self.inventory()
        package = next(p for p in inventory["packages"] if p["name"] == "tslog")
        self.assertEqual(package["missing_optional"],["fixture-other-platform"])
        vendor = self.vendor
        for installed in (vendor/"@esbuild").iterdir():
            binary = self.root/"node_modules/@esbuild"/installed.name/"bin/esbuild"
            self.assertIn(str(binary), inventory["file_sha256"], "the real installed platform optional must be inventoried")

    def test_broken_installed_optional_is_not_absence(self):
        self.package("tslog",optionalDependencies={"fixture-broken":"1.0.0"})
        self.link("node_modules/fixture-broken", "missing-installed-package")
        self.assertNotEqual(self.inspect().returncode,0,"installed package corruption must not become optional absence")

    def test_automatic_jsx_inherited_config_is_rejected_before_export(self):
        self.write("package.json", '{"type":"module"}')
        self.write("tsconfig.json",'{"extends":"./src/compiler.json"}')
        self.write("src/compiler.json",'{"compilerOptions":{"jsx":"react-jsx","jsxImportSource":"./jsx"}}')
        self.write("src/backend/ha-intents.ts", "import './component.tsx';")
        self.write("src/backend/component.tsx", "console.log((<div/>).type);")
        self.write("src/backend/jsx/jsx-runtime.js", "export function jsx(type) { return {type}; }")
        self.write("src/backend/corpus/run_corpus.mts", "import '../component.tsx';")
        self.assertEqual(self.execute(self.root,"src/backend/corpus/run_corpus.mts"),"div")
        result = self.inspect()
        if result.returncode == 0:
            before = json.loads(result.stdout)
            self.assertIn(str(self.root/"src/compiler.json"),before["file_sha256"])
            bundle = self.materialize(before)
            result_remote = subprocess.run(["node",str(bundle/"node_modules/.bin/tsx"),str(bundle/"src/backend/corpus/run_corpus.mts")],capture_output=True,text=True,timeout=15)
            self.assertNotEqual(result_remote.returncode,0,"baseline unexpectedly inventoried JSX runtime")
            self.write("src/compiler.json",'{"compilerOptions":{"jsx":"react-jsxdev","jsxImportSource":"./jsx"}}')
            self.assertNotEqual(exporter.stable_digest(before),exporter.stable_digest(self.inventory()))
        self.assertNotEqual(result.returncode,0,"JSX compiler semantics are outside the supported source graph")
        self.assertIn("unsupported_source_jsx_configuration", result.stderr)


    def test_effective_tsconfig_mappings_refuse_vendor_substitution(self):
        cases = [
            {"compilerOptions":{"paths":{"tslog":["./src/backend/override.ts"]}}},
            {"extends":"./src/mapping.json"},
            {"compilerOptions":{"baseUrl":"./src/backend"}},
        ]
        for config in cases:
            with self.subTest(config=config):
                self.write("tsconfig.json",json.dumps(config))
                self.write("src/mapping.json",json.dumps({"compilerOptions":{"paths":{"tslog":["./backend/override.ts"]}}}))
                self.write("src/backend/override.ts","module.exports = 0;")
                self.write("src/backend/tslog.ts","module.exports = 0;")
                self.write("node_modules/tslog/index.js","module.exports = 1;")
                self.write("src/backend/ha-intents.ts","console.log(require('tslog'));")
                self.write("src/backend/corpus/run_corpus.mts","import '../ha-intents.ts';")
                self.assertEqual(self.execute(self.root,"src/backend/corpus/run_corpus.mts"),"0")
                result = self.inspect()
                if result.returncode == 0:
                    before = json.loads(result.stdout)
                    self.assertEqual(self.execute(self.materialize(before),"src/backend/corpus/run_corpus.mts"),"1")
                    self.write("src/backend/override.ts","module.exports = 2;")
                    self.write("src/backend/tslog.ts","module.exports = 2;")
                    self.assertEqual(exporter.stable_digest(before),exporter.stable_digest(self.inventory()))
                self.assertNotEqual(result.returncode,0,"configured loader resolution must not silently use the vendor fallback")
                self.assertIn("unsupported_source_resolution_config",result.stderr)

    def test_manifest_directed_directory_load_is_rejected(self):
        self.write("src/backend/ha-intents.ts","console.log(require('./feature'));")
        self.write("src/backend/corpus/run_corpus.mts","import '../ha-intents.ts';")
        self.write("src/backend/feature/package.json",'{"main":"actual.cjs"}')
        self.write("src/backend/feature/actual.cjs","module.exports = 0;")
        self.write("src/backend/feature/index.js","module.exports = 1;")
        self.assertEqual(self.execute(self.root,"src/backend/corpus/run_corpus.mts"),"0")
        result = self.inspect()
        if result.returncode == 0:
            before = json.loads(result.stdout)
            self.assertEqual(self.execute(self.materialize(before),"src/backend/corpus/run_corpus.mts"),"1")
            self.write("src/backend/feature/actual.cjs","module.exports = 2;")
            self.assertEqual(exporter.stable_digest(before),exporter.stable_digest(self.inventory()))
        self.assertNotEqual(result.returncode,0,"directory manifest entry cannot be omitted")
        self.assertIn("unsupported_source_directory_resolution",result.stderr)

    def test_accepted_literal_relative_file_binds_digest_and_runtime(self):
        self.write("src/backend/ha-intents.ts","console.log(require('./exact.cjs'));")
        self.write("src/backend/corpus/run_corpus.mts","import '../ha-intents.ts';")
        self.write("src/backend/exact.cjs","module.exports = 0;")
        before = self.inventory()
        self.assertIn(str(self.root/"src/backend/exact.cjs"),before["file_sha256"])
        self.assertEqual(self.execute(self.root,"src/backend/corpus/run_corpus.mts"),"0")
        self.assertEqual(self.execute(self.materialize(before),"src/backend/corpus/run_corpus.mts"),"0")
        self.write("src/backend/exact.cjs","module.exports = 2;")
        after = self.inventory()
        self.assertNotEqual(exporter.stable_digest(before),exporter.stable_digest(after))
        self.assertEqual(self.execute(self.materialize(after),"src/backend/corpus/run_corpus.mts"),"2")

    def assert_wrapper_reason(self, reason, *, script=None, simulated=None):
        actual_run = subprocess.run
        sensitive = "SYNTHETIC_PRIVATE_TOKEN=fixture-only-do-not-log"
        def inventory_process(command, **kwargs):
            self.assertEqual(command[:5],["docker","exec","candidate","/usr/local/bin/node","-e"])
            self.assertEqual(command[5],(EXPORTER.parent/"inspect_corpus_inputs.cjs").read_text())
            result = simulated or actual_run(["node","-e",script or self.relocated_script()],**kwargs)
            self.assertNotEqual(result.returncode,0)
            result.stderr += "\n" + sensitive + "\n" + "synthetic-user-text"*2000
            return result
        with patch.object(exporter.subprocess,"run",side_effect=inventory_process):
            with self.assertRaises(RuntimeError) as failure:
                exporter.inspect_inputs("candidate")
        message = str(failure.exception)
        self.assertIn("reason="+reason,message)
        self.assertRegex(message,r"returncode=-?[0-9]+")
        self.assertLess(len(message),200)
        self.assertNotIn(sensitive,message)
        self.assertNotIn("synthetic-user-text",message)
        self.assertNotIn(str(self.root),message)

    def test_wrapper_reports_missing_parser_without_sensitive_stderr(self):
        script = self.relocated_script().replace("internal/deps/acorn/acorn/dist/acorn","synthetic-missing-parser")
        self.assert_wrapper_reason("candidate_bundled_syntax_parser_missing",script=script)

    def test_wrapper_reports_invalid_optional_metadata_without_sensitive_stderr(self):
        self.package("tslog",optionalDependencies={"fixture-invalid":"1.0.0"})
        self.write("node_modules/fixture-invalid/package.json","{invalid-json")
        self.assert_wrapper_reason("invalid_package_config")

    def test_wrapper_unknown_failure_has_only_fixed_reason_and_returncode(self):
        failure = subprocess.CompletedProcess([],73,"","Error: SYNTHETIC_PRIVATE_TOKEN=fixture-only\n")
        self.assert_wrapper_reason("unclassified",simulated=failure)


    def runtime_graph(self, source):
        node = Path(shutil.which("node"))
        target = self.root / "usr/local/bin/node"
        shutil.copy2(node.resolve(), target)
        self.write("src/backend/ha-intents.ts", source)
        self.write("src/backend/corpus/run_corpus.mts", "import '../ha-intents.ts';")

    def assert_runtime_roundtrip(self, inventory, expected):
        bundle = self.materialize(inventory)
        node = bundle / "usr/local/bin/node"
        self.assertEqual(hashlib.sha256(node.read_bytes()).hexdigest(),
                         hashlib.sha256(Path(shutil.which("node")).read_bytes()).hexdigest())
        self.assertEqual(self.execute(self.root, "src/backend/corpus/run_corpus.mts"), expected)
        hidden = self.root.with_name(self.root.name + "-candidate-offline")
        self.root.rename(hidden)
        try:
            self.assertEqual(self.execute(bundle, "src/backend/corpus/run_corpus.mts"), expected)
        finally:
            hidden.rename(self.root)
        return bundle

    def test_installed_hoisted_peer_binds_digest_and_materialized_cli(self):
        self.runtime_graph("console.log(require('tslog'));")
        self.package("tslog", peerDependencies={"fixture-peer":"*"})
        self.package("fixture-peer")
        self.write("node_modules/tslog/index.js",
                   "try {module.exports = require('fixture-peer')} catch {module.exports = 1}")
        self.write("node_modules/fixture-peer/index.js", "module.exports = 0;")
        before = self.inventory()
        peer = str(self.root / "node_modules/fixture-peer/index.js")
        if peer not in before["file_sha256"]:
            self.write("node_modules/fixture-peer/index.js", "module.exports = 2;")
            self.assertEqual(exporter.stable_digest(before), exporter.stable_digest(self.inventory()))
            self.write("node_modules/fixture-peer/index.js", "module.exports = 0;")
        self.assert_runtime_roundtrip(before, "0")
        self.assertIn(peer, before["file_sha256"])
        self.write("node_modules/fixture-peer/index.js", "module.exports = 2;")
        after = self.inventory()
        self.assertNotEqual(exporter.stable_digest(before), exporter.stable_digest(after))
        self.assert_runtime_roundtrip(after, "2")

    def test_peer_absence_and_confinement_use_dependency_guards(self):
        self.package("tslog", peerDependencies={"fixture-peer":"*"},
                     peerDependenciesMeta={"fixture-peer":{"optional":True}})
        inventory = self.inventory()
        tslog = next(p for p in inventory["packages"] if p["name"] == "tslog")
        self.assertIn("fixture-peer", tslog["missing_optional"])
        self.write("src/shared/fixture-peer/package.json", '{"name":"fixture-peer","main":"index.js"}')
        self.write("src/shared/fixture-peer/index.js", "module.exports = 0;")
        self.link("node_modules/fixture-peer", "../src/shared/fixture-peer")
        result = self.inspect()
        self.assertNotEqual(result.returncode, 0, "installed optional peer must not escape vendor confinement")
        self.assertIn("vendor_outside_node_modules", result.stderr)

    def test_required_peer_absence_is_not_optional(self):
        self.package("tslog", peerDependencies={"fixture-peer":"*"})
        self.assertNotEqual(self.inspect().returncode, 0, "required missing peer must refuse inventory")

    def test_package_main_outside_closure_is_rejected(self):
        self.runtime_graph("try {console.log(require('tslog'))} catch {console.log(1)}")
        self.package("tslog", main="../actual.cjs")
        self.write("node_modules/tslog/index.js", "module.exports = 1;")
        self.write("node_modules/actual.cjs", "module.exports = 0;")
        self.assertEqual(self.execute(self.root, "src/backend/corpus/run_corpus.mts"), "0")
        result = self.inspect()
        if result.returncode == 0:
            before = json.loads(result.stdout)
            self.assertEqual(self.execute(self.materialize(before), "src/backend/corpus/run_corpus.mts"), "1")
            self.write("node_modules/actual.cjs", "module.exports = 2;")
            self.assertEqual(exporter.stable_digest(before), exporter.stable_digest(self.inventory()))
        self.assertNotEqual(result.returncode, 0, "resolved entry outside inventoried package cannot be accepted")
        self.assertIn("package_entry_outside_closure", result.stderr)

    def test_relative_esm_url_spellings_refuse_before_archive(self):
        for request in ["./dep.mts?probe.mts", "./dep.mts#probe.mts", "./%64ep.mts"]:
            with self.subTest(request=request):
                self.runtime_graph("export {};")
                self.write("package.json", '{"type":"module"}')
                self.write("src/backend/ha-intents.ts",
                           "import("+json.dumps(request)+").then(m=>console.log(m.default)).catch(()=>console.log(1));")
                self.write("src/backend/dep.mts", "export default 0;")
                self.write("src/backend/" + request[2:], "export default 1;")
                self.assertEqual(self.execute(self.root, "src/backend/corpus/run_corpus.mts"), "0")
                result = self.inspect()
                if result.returncode == 0:
                    before = json.loads(result.stdout)
                    self.assertEqual(self.execute(self.materialize(before), "src/backend/corpus/run_corpus.mts"), "1")
                    self.write("src/backend/dep.mts", "export default 2;")
                    self.assertEqual(exporter.stable_digest(before), exporter.stable_digest(self.inventory()))
                self.assertNotEqual(result.returncode, 0, "URL spelling cannot be treated as a filesystem literal")
                self.assertIn("unsupported_source_url_request", result.stderr)

    def test_tsx_executable_must_match_declared_package_bin(self):
        self.runtime_graph("console.log(0);")
        self.package("fixture-cli", dependencies={"fixture-peer":"*"})
        self.package("fixture-peer")
        self.write("node_modules/fixture-peer/index.js", "module.exports = 1;")
        self.write("node_modules/fixture-cli/cli.cjs", "console.log(require('fixture-peer'));")
        cli = self.root / "node_modules/.bin/tsx"
        cli.unlink()
        cli.symlink_to("../fixture-cli/cli.cjs")
        self.assertEqual(self.execute(self.root, "src/backend/corpus/run_corpus.mts"), "1")
        result = self.inspect()
        if result.returncode == 0:
            before = json.loads(result.stdout)
            bundle = self.materialize(before)
            failed = subprocess.run([str(bundle/"usr/local/bin/node"), str(bundle/"node_modules/.bin/tsx")],
                                    cwd=bundle, capture_output=True, text=True, timeout=15)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("fixture-peer", failed.stderr)
            self.write("node_modules/fixture-peer/index.js", "module.exports = 2;")
            self.assertEqual(exporter.stable_digest(before), exporter.stable_digest(self.inventory()))
        self.assertNotEqual(result.returncode, 0, "the executable and parser cannot use different tsx graphs")
        self.assertIn("tsx_executable_mismatch", result.stderr)

    def test_valid_declared_tsx_bin_roundtrip_binds_cli_digest(self):
        self.runtime_graph("console.log(require('tslog'));")
        self.write("node_modules/tslog/index.js", "module.exports = 0;")
        before = self.inventory()
        self.assert_runtime_roundtrip(before, "0")
        cli = self.root / "node_modules/tsx/dist/cli.mjs"
        cli.write_text(cli.read_text() + "\n// synthetic CLI digest mutation\n")
        after = self.inventory()
        self.assertNotEqual(exporter.stable_digest(before), exporter.stable_digest(after))
        self.assert_runtime_roundtrip(after, "0")

    def test_export_cli_logs_actual_argparse_exit_status(self):
        for args, status in [(["--help"], 0), (["--synthetic-invalid"], 2)]:
            with self.subTest(status=status):
                result = subprocess.run([sys.executable, str(EXPORTER), *args],
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, status)
                log_prefix = re.escape(str(Path(tempfile.gettempdir()) / "aisis-corpus-export-"))
                paths = re.findall(r"(?:startup|completion.*?) log=(" + log_prefix + r"[^\s]+/execution.log)", result.stderr)
                self.assertTrue(paths, result.stderr)
                log = Path(paths[0])
                self.addCleanup(shutil.rmtree, log.parent)
                self.assertEqual(log.stat().st_mode & 0o777, 0o600)
                self.assertEqual(log.parent.stat().st_mode & 0o777, 0o700)
                evidence = os.environ.get("CORPUS_TEST_EVIDENCE")
                if evidence:
                    target = Path(evidence) / ("argparse-" + str(status) + ".log")
                    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
                    shutil.copy2(log, target)
                    print("argparse subprocess exit="+str(result.returncode)+" private_log="+str(target), flush=True)
                self.assertIn("startup log=", log.read_text())
                self.assertIn("completion exit="+str(status), log.read_text())
                self.assertIn("completion exit="+str(status), result.stderr)


    def pnpm_cli(self):
        root = self.root / "node_modules/.pnpm/tsx@4.21.0/node_modules/tsx"
        root.parent.mkdir(parents=True)
        (self.root / "node_modules/tsx").rename(root)
        self.link("node_modules/tsx", ".pnpm/tsx@4.21.0/node_modules/tsx")
        search = ":".join(str(p) for p in [root/"dist/node_modules", root/"node_modules",
                                             root.parent, root.parents[2]/"node_modules"])
        # The fixed pnpm POSIX launcher form is supported without interpreting shell.
        shim = r'''#!/bin/sh
basedir=$(dirname "$(echo "$0" | sed -e 's,\\,/,g')")

case `uname` in
    *CYGWIN*|*MINGW*|*MSYS*)
        if command -v cygpath > /dev/null 2>&1; then
            basedir=`cygpath -w "$basedir"`
        fi
    ;;
esac

if [ -z "$NODE_PATH" ]; then
  export NODE_PATH="@SEARCH@"
else
  export NODE_PATH="@SEARCH@:$NODE_PATH"
fi
if [ -x "$basedir/node" ]; then
  exec "$basedir/node"  "$basedir/../tsx/dist/cli.mjs" "$@"
else
  exec node  "$basedir/../tsx/dist/cli.mjs" "$@"
fi
'''
        cli = self.root / "node_modules/.bin/tsx"
        cli.unlink()
        cli.write_text(shim.replace("@SEARCH@", search))
        cli.chmod(0o755)
        return cli

    def test_known_pnpm_cli_roundtrip_and_modified_shim_rejection(self):
        self.runtime_graph("console.log(0);")
        cli = self.pnpm_cli()
        before = self.inventory()
        self.assert_runtime_roundtrip(before, "0")
        cli.write_text(cli.read_text() + "\nprintf synthetic-extra-command\\n\n")
        result = self.inspect()
        self.assertNotEqual(result.returncode, 0, "only the fixed launcher may select the declared tsx bin")
        self.assertIn("tsx_executable_mismatch", result.stderr)

    def test_pnpm_cli_alternate_node_is_rejected(self):
        self.runtime_graph("console.log(0);")
        self.pnpm_cli()
        self.write("node_modules/.bin/node", "#!/bin/sh\nprintf synthetic-node\\n\n")
        (self.root / "node_modules/.bin/node").chmod(0o755)
        result = self.inspect()
        self.assertNotEqual(result.returncode, 0, "launcher cannot silently select an unbound Node")
        self.assertIn("tsx_executable_mismatch", result.stderr)


if __name__ == "__main__":
    unittest.main()
