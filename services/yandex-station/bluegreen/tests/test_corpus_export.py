"""Synthetic exporter confinement and exact runtime transport contracts.

Inventory fixtures use real tsx 4.21.0/get-tsconfig 4.14.0 dependencies installed on
CI/RunPod, addressed by CORPUS_TEST_VENDOR (defaults to bluegreen/node_modules).
"""
from pathlib import Path
import importlib.util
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
        vendor = Path(os.environ.get("CORPUS_TEST_VENDOR", EXPORTER.parent / "node_modules"))
        for name in ["get-tsconfig", "resolve-pkg-maps"]:
            shutil.copytree(vendor / name, self.root / "node_modules" / name)
        self.package("tsx", dependencies={"get-tsconfig": "4.14.0"})
        self.write("node_modules/tsx/cli.js", "")
        self.link("node_modules/.bin/tsx", "../tsx/cli.js")

    def write(self, name, content):
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)

    def link(self, name, target):
        link = self.root / name
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target)

    def package(self, name, directory=None, **info):
        self.write("node_modules/" + (directory or name) + "/package.json",
                   json.dumps({"name": name, "version": "1.0.0", "main": "index.js", **info}))
        self.write("node_modules/" + (directory or name) + "/index.js", "")

    def relocated_script(self):
        script = (EXPORTER.parent / "inspect_corpus_inputs.cjs").read_text()
        # Segment searches are relative to the complete path, not filesystem roots.
        segment_search = "root.lastIndexOf('/node_modules/') + '/node_modules'.length"
        script = script.replace(segment_search, "CORPUS_MODULE_SEGMENT_SEARCH")
        for absolute in ["/src/", "/node_modules/", "/package.json", "/tsconfig.json", "/usr/local/bin/node"]:
            script = script.replace(absolute, str(self.root) + absolute)
        return script.replace("CORPUS_MODULE_SEGMENT_SEARCH", segment_search)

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
        vendor = Path(os.environ.get("CORPUS_TEST_VENDOR", EXPORTER.parent / "node_modules"))
        result = subprocess.run(["node", str(vendor / "tsx/dist/cli.mjs"),
                                 str(self.root / "src/backend/corpus/resolve.mts")],
                                capture_output=True, text=True, timeout=15)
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

    def assert_config_parity(self, require_strict=True):
        inventory = self.inventory()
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
        archive = self.root / "synthetic-rootfs.tar.gz"
        with patch.object(exporter.subprocess, "run", side_effect=synthetic_container_tar):
            exporter.export_archive("candidate", sorted(set(source["file_sha256"]) | set(source["symlinks"])), archive)
        with tarfile.open(archive, "r:gz") as packed:
            runner.materialize_members(packed, runner.checked_members(packed, source), source, bundle)
        runner.verify_files(bundle, source)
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


if __name__ == "__main__":
    unittest.main()
