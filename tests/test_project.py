import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfReader, PdfWriter


ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_single_page_pdf(path: Path, width: int = 72, height: int = 72) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=width, height=height)
    with path.open("wb") as stream:
        writer.write(stream)
    return path.read_bytes()


class ThemeProjectTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.exporter = load_module("export_pdf", TOOLS / "export_pdf.py")
        cls.installer = load_module("install_theme", TOOLS / "install_theme.py")
        cls.menu = load_module("configure_typora_menu", TOOLS / "configure_typora_menu.py")

    def test_menu_refresh_uses_python_launcher_and_keeps_other_settings(self):
        with tempfile.TemporaryDirectory() as temporary:
            profile_path = Path(temporary) / "profile.data"
            profile = {
                "theme": "other-theme.css",
                "customExport": [
                    {"key": key, "name": "old", "type": "custom"}
                    for key in ("custom", "custom1", "custom2")
                ],
                **{f"export.{key}": {"command": "old", "showOutput": False}
                   for key in ("custom", "custom1", "custom2")},
            }
            profile_path.write_text(json.dumps(profile).encode("utf-8").hex(), encoding="ascii")
            self.assertTrue(self.menu.configure(profile_path))
            updated = json.loads(bytes.fromhex(profile_path.read_text(encoding="ascii")).decode("utf-8"))
            self.assertEqual(updated["theme"], "other-theme.css")
            self.assertEqual([item["name"] for item in updated["customExport"]], ["原版", "公司", "个人"])
            for key, (_, mode) in self.menu.ENTRIES.items():
                command = updated[f"export.{key}"]["command"]
                self.assertIn("typora_export_launcher.ps1", command)
                self.assertIn(f"-Mode {mode}", command)
                self.assertNotIn("outputPath", command)
                self.assertFalse(updated[f"export.{key}"]["showOutput"])
            self.assertEqual(len(list(profile_path.parent.glob("profile.data.*.bak"))), 1)
            self.assertFalse(self.menu.configure(profile_path))

    def test_menu_creates_missing_slots_without_overwriting_other_exports(self):
        other = {"key": "docx", "name": "Word", "type": "docx"}
        for profile in ({}, {"customExport": []}, {"customExport": [other, {"key": "custom1", "type": "custom"}],
                                                   "export.custom2": {"showOutput": False}}):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as temporary:
                path = Path(temporary) / "profile.data"
                original = json.dumps(profile).encode().hex()
                path.write_text(original, encoding="ascii")
                self.assertTrue(self.menu.configure(path))
                updated = json.loads(bytes.fromhex(path.read_text("ascii")))
                rows = updated["customExport"]
                if profile.get("customExport"):
                    self.assertEqual(rows[0], other)
                    self.assertFalse(updated["export.custom2"]["showOutput"])
                for key, (name, mode) in self.menu.ENTRIES.items():
                    self.assertEqual([r for r in rows if r["key"] == key], [dict(key=key, name=name, type="custom")])
                    self.assertIn(f"-Mode {mode}", updated[f"export.{key}"]["command"])
                self.assertFalse(self.menu.configure(path))
                self.assertEqual([p.read_text("ascii") for p in path.parent.glob("*.bak")], [original])

    @unittest.skipUnless(shutil.which("pwsh"), "PowerShell 7 required for the Typora launcher")
    def test_launcher_resolves_python_without_a_machine_registry(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            tools = root / "tools"
            tools.mkdir()
            launcher = Path(shutil.copy(TOOLS / "typora_export_launcher.ps1", tools))
            (tools / "export_pdf.py").write_text("import sys; print('export', *sys.argv[1:])", encoding="utf-8")
            config = root / ".typora-theme-pack.local.json"
            env = dict(os.environ, PATH=str(root), TYPORA_THEME_PACK_PYTHON="")
            command = [shutil.which("pwsh"), "-NoProfile", "-File", str(launcher),
                       "-InputPath", "input file.md", "-Mode", "company"]

            def run():
                return subprocess.run(command, env=env, capture_output=True, text=True, check=True).stdout.strip()

            for name in ("python", "py"):
                stub = root / (name + ".cmd" if os.name == "nt" else name)
                stub.write_text(f"@echo {name} %*" if os.name == "nt" else f'#!/bin/sh\necho {name} "$@"\n')
                stub.chmod(0o755)
                self.assertTrue(run().startswith("py -3 -B" if name == "py" else "python -B"))
            config.write_text(json.dumps({"python": sys.executable}), encoding="utf-8")
            env["TYPORA_THEME_PACK_PYTHON"] = str(root / "missing")
            self.assertEqual(run(), "export --input input file.md --mode company")
            env["TYPORA_THEME_PACK_PYTHON"] = str(stub)
            self.assertTrue(run().startswith("py -B"))

    def test_live_output_replacement_failure_preserves_previous_snapshot(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "live.json"
            target.write_bytes(b'{"old":true}')
            argv = ["install_theme.py", "verify", "--theme-dir", str(root), "--live-output", str(target),
                    "--profile-data", "profile.data", "--host-python-registry", "python.json"]
            with patch.object(sys, "argv", argv), patch.object(self.installer, "live_snapshot", return_value={"new": True}), \
                    patch.object(os, "replace", side_effect=PermissionError), self.assertRaises(PermissionError):
                self.installer.main()
            self.assertEqual(target.read_bytes(), b'{"old":true}')
            self.assertEqual(list(root.iterdir()), [target])

    def assert_no_staged_outputs(self, root: Path):
        self.assertEqual(
            list(root.glob(f"{self.exporter.STAGED_OUTPUT_PREFIX}*{self.exporter.STAGED_OUTPUT_SUFFIX}")),
            [],
        )

    def test_package_exposes_exactly_one_typora_app_theme(self):
        root_themes = sorted(path.name for path in (ROOT / "themes").glob("*.css"))

        self.assertEqual(root_themes, ["verdant-mint.css"])
        self.assertTrue((ROOT / "themes" / "verdant" / "base.css").is_file())

    def test_export_profile_meanings_are_separate(self):
        original = self.exporter.profile_css("original")
        company = self.exporter.profile_css("company")
        personal = self.exporter.profile_css("personal")

        self.assertIn("--ink: #24292f", original)
        self.assertNotIn("#07854b", original)
        self.assertIn('"HarmonyOS Sans SC"', original)
        self.assertIn("--brand: #243b53", company)
        self.assertNotIn("#07854b", company)
        self.assertNotIn("#078d50", company)
        self.assertNotIn("#f7faf8", company)
        self.assertIn("border-bottom: 0", company)
        for forbidden in ("CORPORATE DOCUMENT", "client", "客户", "fake brand"):
            self.assertNotIn(forbidden.casefold(), company.casefold())
        self.assertIn("#07854b", personal)
        self.assertIn("#078d50", personal)

    def test_exporter_profiles_work_without_preview_dependencies(self):
        script = (
            "import importlib.abc, sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "class BlockPreviewDependencies(importlib.abc.MetaPathFinder):\n"
            "    def find_spec(self, fullname, path=None, target=None):\n"
            "        if fullname.split('.', 1)[0] in {'PIL', 'markdown', 'render_previews'}:\n"
            "            raise ModuleNotFoundError(fullname)\n"
            "sys.meta_path.insert(0, BlockPreviewDependencies())\n"
            "import export_pdf\n"
            "for mode in export_pdf.MODES:\n"
            "    assert export_pdf.profile_css(mode).strip(), mode\n"
        )
        result = subprocess.run(
            [sys.executable, "-I", "-c", script, str(TOOLS)], capture_output=True, text=True
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_exporter_passes_profile_css_without_rewriting_markdown(self):
        command = self.exporter.build_converter_command(
            Path("converter.py"),
            Path("source.md"),
            Path("output.pdf"),
            Path("profile.css"),
            "ignore",
            2,
        )

        self.assertIn("--css-file", command)
        self.assertIn("profile.css", command)
        self.assertIn("--document-style-policy", command)
        self.assertIn("ignore", command)
        self.assertIn("--expected-pages", command)

    def test_exporter_requires_an_explicit_external_converter(self):
        with tempfile.TemporaryDirectory() as temporary:
            missing_config = Path(temporary) / "missing.json"
            with patch.dict(os.environ, {"MD_PDF_TOOLKIT_CONVERTER": ""}, clear=True):
                with self.assertRaisesRegex(
                    FileNotFoundError, "No Markdown PDF converter configured"
                ):
                    self.exporter.resolve_converter(config_path=missing_config)

    def test_exporter_uses_persistent_machine_local_converter(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            converter = root / "converter.py"
            converter.write_text("# compatible test converter\n", encoding="utf-8")
            config = root / ".typora-theme-pack.local.json"
            config.write_text(
                json.dumps(
                    {
                        "schema": self.exporter.LOCAL_CONFIG_SCHEMA,
                        "converter": str(converter),
                    }
                ),
                encoding="utf-8",
            )

            with patch.dict(os.environ, {"MD_PDF_TOOLKIT_CONVERTER": ""}, clear=True):
                self.assertEqual(
                    self.exporter.resolve_converter(config_path=config),
                    converter.resolve(),
                )

    def test_converter_configuration_is_atomic_and_versioned(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            converter = root / "converter.py"
            converter.write_text("# compatible test converter\n", encoding="utf-8")
            config = root / ".typora-theme-pack.local.json"

            saved = self.exporter.save_local_converter(str(converter), config)
            payload = json.loads(config.read_text(encoding="utf-8"))

            self.assertEqual(saved, converter.resolve())
            self.assertEqual(payload["schema"], self.exporter.LOCAL_CONFIG_SCHEMA)
            self.assertEqual(Path(payload["converter"]), converter.resolve())
            self.assertEqual(list(root.glob(f"{config.name}.*.tmp")), [])

    def test_blank_typora_output_placeholder_uses_default_filename(self):
        source = Path("项目说明.md")

        self.assertEqual(
            self.exporter.resolve_output_path(source, "personal", ""),
            Path("项目说明-个人.pdf"),
        )
        self.assertEqual(
            self.exporter.resolve_output_path(source, "company", "   "),
            Path("项目说明-公司.pdf"),
        )

    def test_noop_converter_cannot_reuse_stale_pdf(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.md"
            source.write_text("# Current source\n", encoding="utf-8")
            output = root / "output.pdf"
            old_pdf = write_single_page_pdf(output)
            converter = root / "noop_converter.py"
            converter.write_text("raise SystemExit(0)\n", encoding="utf-8")

            argv = [
                "export_pdf.py",
                "--input",
                str(source),
                "--mode",
                "original",
                "--output",
                str(output),
                "--converter",
                str(converter),
            ]
            with patch.object(sys, "argv", argv), patch("builtins.print"):
                result = self.exporter.main()

            self.assertEqual(result, 1)
            self.assertEqual(output.read_bytes(), old_pdf)
            self.assert_no_staged_outputs(root)

    def test_failed_converter_preserves_existing_pdf_and_removes_stage(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.md"
            source.write_text("# Current source\n", encoding="utf-8")
            output = root / "output.pdf"
            old_pdf = write_single_page_pdf(output)
            converter = root / "failed_converter.py"
            converter.write_text(
                "from pathlib import Path\n"
                "import sys\n"
                "output = Path(sys.argv[sys.argv.index('--output') + 1])\n"
                "output.write_bytes(b'%PDF-1.7\\n' + b'failed' * 400 + b'\\n%%EOF\\n')\n"
                "raise SystemExit(7)\n",
                encoding="utf-8",
            )

            argv = [
                "export_pdf.py",
                "--input",
                str(source),
                "--mode",
                "original",
                "--output",
                str(output),
                "--converter",
                str(converter),
            ]
            with patch.object(sys, "argv", argv), patch("builtins.print"):
                result = self.exporter.main()

            self.assertEqual(result, 7)
            self.assertEqual(output.read_bytes(), old_pdf)
            self.assert_no_staged_outputs(root)

    def test_pdf_shaped_junk_cannot_replace_existing_pdf(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.md"
            source.write_text("# Current source\n", encoding="utf-8")
            output = root / "output.pdf"
            old_pdf = write_single_page_pdf(output)
            converter = root / "junk_converter.py"
            converter.write_text(
                "from pathlib import Path\nimport sys\n"
                "output = Path(sys.argv[sys.argv.index('--output') + 1])\n"
                "output.write_bytes(b'%PDF-1.7\\n' + b'junk' * 400 + b'\\n%%EOF\\n')\n",
                encoding="utf-8",
            )
            argv = ["export_pdf.py", "--input", str(source), "--mode", "original", "--output", str(output), "--converter", str(converter)]
            with patch.object(sys, "argv", argv), patch("builtins.print"):
                result = self.exporter.main()
            self.assertEqual(result, 1)
            self.assertEqual(output.read_bytes(), old_pdf)
            self.assert_no_staged_outputs(root)

    def test_zero_page_pdf_cannot_replace_existing_pdf(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.md"
            source.write_text("# Current source\n", encoding="utf-8")
            output = root / "output.pdf"
            old_pdf = write_single_page_pdf(output)
            converter = root / "zero_page_converter.py"
            converter.write_text(
                "from pathlib import Path\nimport sys\nfrom pypdf import PdfWriter\n"
                "output = Path(sys.argv[sys.argv.index('--output') + 1])\n"
                "writer = PdfWriter()\nwith output.open('wb') as stream: writer.write(stream)\n",
                encoding="utf-8",
            )
            argv = ["export_pdf.py", "--input", str(source), "--mode", "original", "--output", str(output), "--converter", str(converter)]
            with patch.object(sys, "argv", argv), patch("builtins.print"):
                result = self.exporter.main()
            self.assertEqual(result, 1)
            self.assertEqual(output.read_bytes(), old_pdf)
            self.assert_no_staged_outputs(root)

    def test_incomplete_successful_export_cannot_replace_existing_pdf(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "报告.第 1 稿.md"
            source.write_text("# 本期\n", encoding="utf-8")
            output = root / "报告.第 1 稿-公司.pdf"
            old_pdf = write_single_page_pdf(output)
            converter = root / "converter.py"
            converter.write_text(
                "from pathlib import Path\nimport sys\n"
                "output = Path(sys.argv[sys.argv.index('--output') + 1])\n"
                "output.write_bytes(Path(__file__).with_suffix('.pdf').read_bytes())\n",
                encoding="utf-8",
            )
            staged = converter.with_suffix(".pdf")
            page = write_single_page_pdf(staged, width=144)
            argv = ["export_pdf.py", "--input", str(source), "--mode", "company",
                    "--converter", str(converter)]
            for data, extra in (
                (page, ["--expected-pages", "2"]),
                (page.rstrip()[:-1], []),
                (page + b"\n5 0 obj\n<< /Type /Page", []),
            ):
                with self.subTest(extra=extra, size=len(data)):
                    staged.write_bytes(data)
                    with patch.object(sys, "argv", argv + extra), patch("builtins.print"):
                        self.assertEqual(self.exporter.main(), 1)
                    self.assertEqual(output.read_bytes(), old_pdf)
                    self.assert_no_staged_outputs(root)

    def test_successful_converter_atomically_replaces_pdf_without_residue(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.md"
            source.write_text("# Current source\n", encoding="utf-8")
            output = root / "output.pdf"
            old_pdf = write_single_page_pdf(output)
            converter = root / "successful_converter.py"
            converter.write_text(
                "from pathlib import Path\n"
                "import sys\n"
                "from pypdf import PdfWriter\n"
                "output = Path(sys.argv[sys.argv.index('--output') + 1])\n"
                "writer = PdfWriter()\n"
                "writer.add_blank_page(width=144, height=144)\n"
                "with output.open('wb') as stream: writer.write(stream)\n",
                encoding="utf-8",
            )

            argv = [
                "export_pdf.py",
                "--input",
                str(source),
                "--mode",
                "original",
                "--output",
                str(output),
                "--converter",
                str(converter),
            ]
            with patch.object(sys, "argv", argv), patch("builtins.print"):
                result = self.exporter.main()

            self.assertEqual(result, 0)
            self.assertNotEqual(output.read_bytes(), old_pdf)
            reader = PdfReader(output)
            self.assertEqual(len(reader.pages), 1)
            self.assertEqual(float(reader.pages[0].mediabox.width), 144.0)
            self.assertEqual(source.read_text(encoding="utf-8"), "# Current source\n")
            self.assert_no_staged_outputs(root)

    def test_staged_output_uses_short_name_for_long_output_basename(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / (("x" * 240) + ".pdf")
            staged = self.exporter.reserve_staged_output_path(output)
            self.assertEqual(staged.parent, root)
            self.assertTrue(staged.name.startswith(self.exporter.STAGED_OUTPUT_PREFIX))
            self.assertTrue(staged.name.endswith(self.exporter.STAGED_OUTPUT_SUFFIX))
            self.assertLess(len(staged.name), 255)
            self.assertFalse(staged.exists())
            self.assert_no_staged_outputs(root)

    def test_cleanup_failure_does_not_mask_converter_returncode(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.md"
            source.write_text("# Current source\n", encoding="utf-8")
            output = root / "output.pdf"
            old_pdf = write_single_page_pdf(output)
            converter = root / "failed_converter.py"
            converter.write_text(
                "from pathlib import Path\nimport sys\n"
                "output = Path(sys.argv[sys.argv.index('--output') + 1])\n"
                "output.write_bytes(b'partial output')\nraise SystemExit(7)\n",
                encoding="utf-8",
            )
            argv = ["export_pdf.py", "--input", str(source), "--mode", "original", "--output", str(output), "--converter", str(converter)]
            original_unlink = Path.unlink
            def unlink_with_stage_failure(path, missing_ok=False):
                if path.name.startswith(self.exporter.STAGED_OUTPUT_PREFIX) and path.name.endswith(self.exporter.STAGED_OUTPUT_SUFFIX):
                    raise OSError("simulated staged cleanup failure")
                return original_unlink(path, missing_ok=missing_ok)
            with patch.object(Path, "unlink", new=unlink_with_stage_failure), patch.object(sys, "argv", argv), patch("sys.stderr", new_callable=io.StringIO) as stderr:
                result = self.exporter.main()
            self.assertEqual(result, 7)
            self.assertEqual(output.read_bytes(), old_pdf)
            self.assertIn("Warning: cannot remove temporary file", stderr.getvalue())

    def test_exporter_rejects_non_pdf_output_before_converter_runs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.md"
            source.write_text("# Current source\n", encoding="utf-8")
            output = root / "output.txt"
            converter = root / "converter.py"
            converter.write_text("raise SystemExit(0)\n", encoding="utf-8")
            argv = ["export_pdf.py", "--input", str(source), "--mode", "original", "--output", str(output), "--converter", str(converter)]
            with patch.object(sys, "argv", argv), patch.object(self.exporter.subprocess, "run") as run, patch("builtins.print"):
                result = self.exporter.main()
            self.assertEqual(result, 2)
            run.assert_not_called()

    def test_exporter_rejects_output_that_replaces_converter(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.md"
            source.write_text("# Current source\n", encoding="utf-8")
            converter = root / "converter.pdf"
            converter.write_text("raise SystemExit(0)\n", encoding="utf-8")
            original_converter = converter.read_bytes()
            argv = ["export_pdf.py", "--input", str(source), "--mode", "original", "--output", str(converter), "--converter", str(converter)]
            with patch.object(sys, "argv", argv), patch.object(self.exporter.subprocess, "run") as run, patch("builtins.print"):
                result = self.exporter.main()
            self.assertEqual(result, 2)
            self.assertEqual(converter.read_bytes(), original_converter)
            run.assert_not_called()

    def test_public_docs_do_not_contain_machine_specific_paths(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")

        self.assertIsNone(re.search(r"[A-Za-z]:\\", readme))
        self.assertNotIn(".agents", readme)

    def test_default_pdf_filenames_use_concise_chinese_suffixes(self):
        source = Path("项目说明.md")

        self.assertEqual(
            self.exporter.default_output_path(source, "original"),
            Path("项目说明-原版.pdf"),
        )
        self.assertEqual(
            self.exporter.default_output_path(source, "personal"),
            Path("项目说明-个人.pdf"),
        )
        self.assertEqual(
            self.exporter.default_output_path(source, "company"),
            Path("项目说明-公司.pdf"),
        )

    def test_typora_code_fence_lines_do_not_inherit_block_cards(self):
        css = (ROOT / "themes" / "verdant" / "base.css").read_text(encoding="utf-8")

        self.assertIn("#write .md-fences .CodeMirror pre", css)
        self.assertIn("#write .md-fences pre.CodeMirror-line", css)
        reset = css.split("#write .md-fences .CodeMirror pre", 1)[1].split("}", 1)[0]
        self.assertIn("border-radius: 0", reset)
        self.assertIn("background: transparent", reset)
        self.assertIn("box-shadow: none", reset)

    def test_installer_preserves_unrelated_themes_and_verifies_hashes(self):
        with tempfile.TemporaryDirectory() as temporary:
            theme_dir = Path(temporary) / "themes"
            theme_dir.mkdir(parents=True)
            unrelated = theme_dir / "unrelated.css"
            unrelated.write_text("body { color: red; }\n", encoding="utf-8")

            installed = self.installer.install(theme_dir)
            verified = self.installer.verify(theme_dir)

            self.assertTrue(installed["verified"])
            self.assertTrue(verified["verified"])
            self.assertTrue(unrelated.is_file())
            self.assertEqual(unrelated.read_text(encoding="utf-8"), "body { color: red; }\n")
            self.assertTrue((theme_dir / "verdant-mint.css").is_file())
            self.assertTrue((theme_dir / "verdant" / "base.css").is_file())

    def test_save_local_converter_preserves_existing_python_field(self) -> None:
        with tempfile.TemporaryDirectory() as temp_text:
            temp = Path(temp_text)
            converter = temp / "conv.py"
            converter.write_text("# dummy\n", encoding="utf-8")
            config_path = temp / ".typora-theme-pack.local.json"
            config_path.write_text(
                json.dumps(
                    {
                        "schema": "typora-theme-pack.local-converter.v1",
                        "converter": str(converter),
                        "python": "E:/Tools/python/python.exe",
                    }
                ),
                encoding="utf-8",
            )
            self.exporter.save_local_converter(str(converter), config_path=config_path)
            saved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["converter"], str(converter.resolve()))
            self.assertEqual(saved["python"], "E:/Tools/python/python.exe")

    def test_live_snapshot_validates_config_schema_and_empty_profile(self) -> None:
        from argparse import Namespace
        with tempfile.TemporaryDirectory() as temp_text:
            temp = Path(temp_text)
            install_root = temp / "install"
            (install_root / "tools").mkdir(parents=True)
            (install_root / "tools" / "typora_export_launcher.ps1").write_text("# ok\n", encoding="utf-8")
            (install_root / "tools" / "export_pdf.py").write_text("# ok\n", encoding="utf-8")
            conv = temp / "conv.py"
            conv.write_text("# ok\n", encoding="utf-8")
            py_exe = temp / "python.exe"
            py_exe.write_text("exe", encoding="utf-8")
            py_reg = temp / "python.json"
            py_reg.write_text(json.dumps({"executable": str(py_exe)}), encoding="utf-8")
            profile_path = temp / "profile.data"
            profile_path.write_text(json.dumps({}).encode("utf-8").hex(), encoding="ascii")
            # Missing schema in local config -> menus must report 未取得
            cfg = install_root / ".typora-theme-pack.local.json"
            cfg.write_text(json.dumps({"converter": str(conv)}), encoding="utf-8")
            args = Namespace(installation_root=install_root, profile_data=profile_path, host_python_registry=py_reg)
            snap_bad = self.installer.live_snapshot({"files": []}, args)
            self.assertEqual(snap_bad["metrics"]["menus"], "未取得")
            self.assertEqual(snap_bad["metrics"]["menu_list"], [])
            # Valid schema + empty profile {} -> menus must report 0/3 without KeyError
            cfg.write_text(
                json.dumps({"schema": self.exporter.LOCAL_CONFIG_SCHEMA, "converter": str(conv)}),
                encoding="utf-8",
            )
            snap_empty = self.installer.live_snapshot({"files": []}, args)
            self.assertEqual(snap_empty["metrics"]["menus"], "0/3")
            self.assertEqual(snap_empty["metrics"]["menu_list"], [])


if __name__ == "__main__":
    unittest.main()
