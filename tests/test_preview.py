"""Offline checks for preview build isolation, watching, and server behavior."""
import contextlib
import errno
from functools import partial
import http.client
from http import HTTPStatus
import importlib.util
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from threading import Event, Thread, Timer
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("preview", Path(__file__).resolve().parents[1] / "preview.py")
preview = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preview)


class PreviewTests(unittest.TestCase):
    def preview_root(self, root):
        for name in ("assets", "scripts", "_site"):
            (root / name).mkdir(parents=True)
        (root / "index.html").write_text("source")
        (root / "robots.txt").write_text("robots")
        (root / "_site/index.html").write_text("last good build")

    def test_build_only_does_not_bind_preview_port(self):
        with patch.object(preview.sys, "argv", ["preview.py", "--build-only"]), \
                patch.object(preview, "ensure_dependencies"), \
                patch.object(preview, "rebuild", return_value=True) as rebuild, \
                patch.object(preview, "PreviewServer") as server:
            preview.main()
        self.assertTrue(rebuild.call_args.kwargs["initial"])
        self.assertTrue(rebuild.call_args.kwargs["options"].build_only)
        server.assert_not_called()

    def test_startup_failure_serves_last_good_site_and_watches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copy2(preview.ROOT / "preview.py", root / "preview.py")
            shutil.copytree(preview.ROOT / "scripts", root / "scripts",
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            for folder in ("assets", "content", "data", "_site"):
                (root / folder).mkdir()
            for name in preview.scripts.build.SOURCE_FILES:
                (root / name).write_text("source", encoding="utf-8")
            (root / "data/schema.json").write_text("{invalid json", encoding="utf-8")
            (root / "_site/index.html").write_text("last good build", encoding="utf-8")
            proc = subprocess.Popen(
                [preview.sys.executable, "-B", str(root / "preview.py"), "--port", "0"],
                cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
            )
            watchdog = Timer(10, proc.kill)
            watchdog.start()
            lines, match = [], None
            try:
                for line in proc.stdout:
                    lines.append(line)
                    match = re.search(r"http://127\.0\.0\.1:(\d+)/", line)
                    if match:
                        break
                output = "".join(lines)
                self.assertIsNotNone(match, output)
                self.assertIn("JSONDecodeError", output)
                self.assertIn("Build failed", output)
                connection = http.client.HTTPConnection("127.0.0.1", int(match.group(1)), timeout=5)
                try:
                    connection.request("GET", "/index.html")
                    response = connection.getresponse()
                    self.assertEqual(response.status, HTTPStatus.OK)
                    self.assertEqual(response.read(), b"last good build")
                finally:
                    connection.close()
                self.assertIsNone(proc.poll())
            finally:
                watchdog.cancel()
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                proc.stdout.close()
            self.assertEqual((root / "_site/index.html").read_text(encoding="utf-8"), "last good build")

    def test_failed_or_invalid_build_keeps_last_good_site(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.preview_root(root)

            def broken_link(source, staged, options):
                staged.mkdir()
                (staged / "index.html").write_text('<a href="missing.html">Broken</a>')
                return ([], [])

            with patch.object(preview, "ROOT", root), patch.object(preview, "SITE", root / "_site"):
                with patch.object(preview.scripts.build, "build", side_effect=broken_link):
                    with self.assertRaisesRegex(ValueError, "missing local resource"):
                        preview.build()
                with patch.object(preview.scripts.build, "build", side_effect=ValueError("invalid content")):
                    with self.assertRaises(ValueError):
                        preview.build()
            self.assertEqual((root / "_site/index.html").read_text(), "last good build")
            self.assertEqual(list(root.glob(".preview-*")), [])

    def test_atomic_swap_waits_for_readers_and_rolls_back_on_rename_error(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.preview_root(root)
            (root / "_site/stale.txt").write_text("old resource")
            ready = Event()
            errors = []

            def assemble(source, staged, options):
                staged.mkdir()
                (staged / "index.html").write_text("new build")
                ready.set()
                return ([], [])

            def run_build():
                try:
                    preview.build()
                except Exception as error:
                    errors.append(error)

            with patch.object(preview, "ROOT", root), patch.object(preview, "SITE", root / "_site"), \
                    patch.object(preview.scripts.build, "build", side_effect=assemble):
                worker = Thread(target=run_build)
                try:
                    with preview.SERVING_LOCK:
                        worker.start()
                        self.assertTrue(ready.wait(2))
                        self.assertEqual((root / "_site/index.html").read_text(), "last good build")
                finally:
                    worker.join(3)
                self.assertFalse(worker.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual((root / "_site/index.html").read_text(), "new build")
            self.assertFalse((root / "_site/stale.txt").exists())

            rename = Path.rename
            def fail_staged(path, destination):
                if path.name == "site":
                    raise OSError("publication failed")
                return rename(path, destination)

            with patch.object(preview, "ROOT", root), patch.object(preview, "SITE", root / "_site"), \
                    patch.object(preview.scripts.build, "build", side_effect=assemble), \
                    patch.object(Path, "rename", fail_staged):
                with self.assertRaises(OSError):
                    preview.build()
            self.assertEqual((root / "_site/index.html").read_text(), "new build")

    def test_build_refuses_source_and_ancestor_destinations(self):
        with patch.object(preview.scripts.build, "build") as render:
            for path in (preview.ROOT, preview.ROOT.parent, preview.ROOT / "assets"):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    preview.build(destination=path)
            render.assert_not_called()

    def test_dependency_validation_and_bootstrap(self):
        for value in ("not-a-version", "23.0", "27.0"):
            with self.subTest(version=value), patch.object(preview, "REQUIREMENTS", ("packaging>=24,<27",)), \
                    patch.object(preview, "version", return_value=value):
                self.assertFalse(preview.dependencies_valid())

        with patch.object(preview, "REQUIREMENTS", ("packaging>=24,<27",)), \
                patch.object(preview.sys, "prefix", "venv"), \
                patch.object(preview.sys, "base_prefix", "system"), \
                patch.object(preview, "version", side_effect={"packaging": "25.0"}.get), \
                patch.object(preview.subprocess, "run") as install:
            preview.ensure_dependencies()
        install.assert_not_called()

        with tempfile.TemporaryDirectory() as directory, \
                patch.object(preview, "ROOT", Path(directory)), \
                patch.object(preview, "version", side_effect=preview.PackageNotFoundError), \
                patch.object(preview.sys, "platform", "linux"), \
                patch.object(preview.sys, "prefix", preview.sys.base_prefix), \
                patch.object(preview.sys, "argv", ["preview.py", "--port", "8766"]), \
                patch.object(preview.venv, "EnvBuilder") as environment, \
                patch.object(preview.subprocess, "run") as install, \
                patch.object(preview.subprocess, "call", return_value=0) as restart, \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as result:
                preview.ensure_dependencies()
            self.assertEqual(result.exception.code, 0)
            environment.return_value.create.assert_called_once_with(Path(directory) / ".venv")
            self.assertEqual(restart.call_args.args[0][-2:], ["--port", "8766"])

    def test_source_watch_tracks_sources_only_and_recovers_after_failure(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(preview, "ROOT", Path(directory)), \
                patch.object(preview.scripts.build, "SOURCE_FILES", ("robots.txt",)), \
                patch.object(preview.scripts.build, "SOURCE_DIRS", ("content",)):
            root = Path(directory)
            for folder in ("content", "assets", "scripts", "_site", ".venv", ".git"):
                (root / folder).mkdir(parents=True, exist_ok=True)
            original = preview.source_state()
            (root / "_site/index.html").write_text("generated")
            (root / ".git/config").write_text("git")
            self.assertEqual(preview.source_state(), original)
            changed = root / "content/new.md"
            changed.write_text("source")
            self.assertIn(changed, preview.source_state())
            changed.unlink()
            self.assertEqual(preview.source_state(), original)

        with patch.object(preview, "source_state", side_effect=[{1: 1}, {1: 1}, {1: 2}, {1: 2}]), \
                patch.object(preview.time, "sleep", side_effect=[None] * 4 + [KeyboardInterrupt]), \
                patch.object(preview, "build", side_effect=[subprocess.CalledProcessError(1, "build"), (["2 articles"], [])]) as build_call, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(KeyboardInterrupt):
                preview.watch({})
        self.assertEqual(build_call.call_count, 2)
        self.assertIn("Build failed", output.getvalue())
        self.assertIn("Refresh your browser", output.getvalue())

    def test_http_handler_disables_cache_and_overrides_submission_config(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            page = root / "index.html"
            page.write_bytes(b"old")
            original = page.stat()
            server = preview.PreviewServer(("127.0.0.1", 0), partial(preview.PreviewHandler, directory=directory))
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
            try:
                with contextlib.redirect_stderr(io.StringIO()) as log:
                    connection.request("GET", "/index.html")
                    response = connection.getresponse()
                    modified = response.getheader("Last-Modified")
                    self.assertEqual(response.read(), b"old")
                    self.assertEqual(log.getvalue(), "")
                    page.write_bytes(b"new")
                    os.utime(page, ns=(original.st_atime_ns, original.st_mtime_ns))
                    connection.request("GET", "/index.html", headers={"If-Modified-Since": modified})
                    response = connection.getresponse()
                    self.assertEqual(response.status, HTTPStatus.OK)
                    self.assertEqual(response.getheader("Cache-Control"), "no-store")
                    self.assertEqual(response.read(), b"new")
                    connection.request("GET", "/assets/js/submission-config.js")
                    response = connection.getresponse()
                    self.assertEqual(response.status, HTTPStatus.OK)
                    self.assertEqual(response.read(), b"window.UEM_SUBMISSION_CONFIG={enabled:false,localPreview:true};\n")
                    connection.request("GET", "/missing.html")
                    response = connection.getresponse()
                    self.assertEqual(response.status, HTTPStatus.NOT_FOUND)
                    response.read()
                    self.assertIn("/missing.html", log.getvalue())
            finally:
                connection.close()
                server.shutdown()
                worker.join()
                server.server_close()

    def _run_port_case(self, argv, busy_ports=(), assigned_port=51234, occupant=None):
        attempts = []

        class FakeServer:
            def __init__(self, address, handler):
                attempts.append(address)
                if address[1] in busy_ports:
                    raise OSError(errno.EADDRINUSE, "Address already in use")
                self.server_address = (address[0], assigned_port if address[1] == 0 else address[1])

            def __enter__(self):
                return self

            def __exit__(self, *error):
                return False

            def serve_forever(self):
                pass

            def shutdown(self):
                pass

        out, err, code = io.StringIO(), io.StringIO(), None
        with patch.object(preview.sys, "argv", ["preview.py", *argv]), \
                patch.object(preview, "ensure_dependencies"), \
                patch.object(preview, "source_state", return_value={}), \
                patch.object(preview, "rebuild", return_value=True), \
                patch.object(preview, "PreviewServer", FakeServer), \
                patch.object(preview, "inspect_port_occupant", return_value=occupant) as inspect_occupant, \
                patch.object(preview, "watch", side_effect=KeyboardInterrupt), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                preview.main()
            except SystemExit as result:
                code = result.code
        return attempts, inspect_occupant, out.getvalue(), err.getvalue(), code

    def test_port_binding_and_fallback(self):
        attempts, inspect_occupant, out, _, code = self._run_port_case([])
        self.assertIsNone(code)
        self.assertEqual(attempts, [("127.0.0.1", preview.DEFAULT_PORT)])
        inspect_occupant.assert_not_called()

        occupant = {"pid": 4321, "name": "python.exe", "cmdline": r'python.exe "E:\GitHub\Other-Site\preview.py"'}
        attempts, inspect_occupant, out, _, code = self._run_port_case([], busy_ports={preview.DEFAULT_PORT}, occupant=occupant)
        self.assertIsNone(code)
        self.assertEqual(attempts, [("127.0.0.1", preview.DEFAULT_PORT), ("127.0.0.1", 0)])
        self.assertIn("http://127.0.0.1:51234/", out)

        attempts, _, _, err, code = self._run_port_case(["--port", "8765"], busy_ports={8765}, occupant={"pid": 9999, "name": "node.exe", "cmdline": "node server.js"})
        self.assertEqual(code, 1)
        self.assertEqual(attempts, [("127.0.0.1", 8765)])
        self.assertIn("node.exe", err)

    def test_help_and_dependency_check_work_without_third_party_packages(self):
        script = str(Path(preview.__file__).resolve())
        help_run = subprocess.run([preview.sys.executable, "-S", "-B", script, "--help"],
                                  capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(help_run.returncode, 0, help_run.stderr)
        self.assertIn("usage:", help_run.stdout)
        self.assertEqual(help_run.stderr, "")

        deps_run = subprocess.run([preview.sys.executable, "-S", "-B", script, "--check-dependencies"],
                                  capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(deps_run.returncode, 1)
        self.assertEqual(deps_run.stderr, "")


if __name__ == "__main__":
    unittest.main()
