import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pycorio2.driver import cli
from pycorio2.driver.simulator import SimulatedCorio


def run(*argv, stdin_tty=False):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
            mock.patch.dict(os.environ, {}, clear=False), mock.patch("sys.stdin") as stdin:
        os.environ.pop("CORIO_HOST", None)
        stdin.isatty.return_value = stdin_tty
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def run_json(*argv):
    code, out, err = run("--json", *argv)
    return code, json.loads(out) if out.strip() else None, err


class OfflineCommandTests(unittest.TestCase):
    def test_functions(self):
        code, data, _ = run_json("functions")
        self.assertEqual(code, cli.EXIT_OK)
        keys = {item["key"]: item for item in data["functions"]}
        self.assertEqual(keys["h_shift"]["function"], "0x0AD")
        self.assertEqual(keys["h_active"]["safety"], "PROTECTED")
        code, text, _ = run("functions", "--markdown")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertTrue(text.startswith("| Key | Function |"))
        self.assertIn("| `h_shift` | `0x0AD` |", text)

    def test_reference_document_matches_the_registry(self):
        _, table, _ = run("functions", "--markdown")
        document = Path(__file__).resolve().parents[1].joinpath("docs", "CORIO-COMMANDS.md").read_text(encoding="utf-8")
        self.assertTrue(document.endswith(table), "regenerate docs/CORIO-COMMANDS.md with functions --markdown")

    def test_decode(self):
        code, data, _ = run_json("decode", "F44004101120000029A")
        self.assertEqual(code, cli.EXIT_OK)
        packet = data["packets"][0]
        self.assertEqual((packet["kind"], packet["function"], packet["value"]), ("reply", "transition_type", 2))
        code, data, _ = run_json("decode", "F44004101120000029B")
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertEqual(data["packets"][0]["error"], "bad_checksum")

    def test_missing_host_is_a_usage_error_without_network(self):
        code, _, err = run("info")
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("--host", err)

    def test_bad_arguments_exit_with_usage(self):
        with self.assertRaises(SystemExit) as caught, contextlib.redirect_stderr(io.StringIO()):
            cli.main(["write", "h_shift"])
        self.assertEqual(caught.exception.code, cli.EXIT_USAGE)


class SimulatedCommandTests(unittest.TestCase):
    def test_read_commands(self):
        code, data, _ = run_json("--simulate", "read", "h_shift")
        self.assertEqual(code, cli.EXIT_OK)
        self.assertIn("72", json.dumps(data))
        code, data, _ = run_json("--simulate", "read-raw", "0AD")
        self.assertEqual(code, cli.EXIT_OK)
        code, _, err = run("--simulate", "read", "nonsense")
        self.assertEqual(code, cli.EXIT_USAGE)
        # Silent inquiries cost timeout + quiet period each; answer them here to keep the test fast.
        with mock.patch("pycorio2.driver.simulator.SILENT", frozenset()):
            for command in ("info", "state"):
                with self.subTest(command=command):
                    code, text, _ = run("--simulate", command)
                    self.assertEqual(code, cli.EXIT_OK, text)

    def test_no_command_sends_a_read_that_beeps(self):
        received = []
        handle = SimulatedCorio.handle

        def record(device, packet):
            received.append(packet.address.function)
            return handle(device, packet)

        with mock.patch.object(SimulatedCorio, "handle", record), \
                mock.patch("pycorio2.driver.simulator.SILENT", frozenset()):
            self.assertEqual(run("--simulate", "probe")[0], cli.EXIT_OK)
            for argv in (("read", "fan1_status"), ("read-raw", "27F"), ("read-raw", "271", "--channel", "0x11")):
                with self.subTest(argv=argv):
                    code, _, err = run("--simulate", *argv)
                    self.assertEqual(code, cli.EXIT_USAGE)
                    self.assertIn("beep", err)
        self.assertIn(0x0CB, received)
        self.assertFalse({0x271, 0x27F} & set(received))

    def test_writes_need_explicit_enabling(self):
        with mock.patch.object(cli, "make_session", side_effect=AssertionError("must not connect")):
            for argv, expected in (
                (("write", "h_shift", "30"), "--enable-writes"),
                (("write", "output_resolution", "3", "--enable-writes"), "high-impact"),
                (("write", "preset_load", "1", "--enable-writes"), "action"),
                (("write", "h_active", "640", "--enable-writes", "--allow-high-impact", "--allow-actions",
                  "--allow-selector", "--yes"), "never"),
                (("write", "preset_store", "1", "--enable-writes", "--allow-actions", "--yes"), "blocked"),
                (("write", "h_shift", "99999", "--enable-writes", "--yes"), None),
            ):
                with self.subTest(argv=argv):
                    code, _, err = run("--simulate", *argv)
                    if expected is None:
                        self.assertEqual(code, cli.EXIT_USAGE)
                    else:
                        self.assertEqual(code, cli.EXIT_REFUSED, err)
                        self.assertIn(expected, err)

    def test_write_needs_confirmation(self):
        code, _, err = run("--simulate", "write", "h_shift", "30", "--enable-writes")
        self.assertEqual(code, cli.EXIT_REFUSED)
        self.assertIn("not confirmed", err)
        with mock.patch("builtins.input", return_value="no"):
            code, _, err = run("--simulate", "write", "h_shift", "30", "--enable-writes", stdin_tty=True)
        self.assertEqual(code, cli.EXIT_REFUSED)

    def test_confirmed_write(self):
        code, data, err = run_json("--simulate", "write", "h_shift", "30", "--enable-writes", "--yes")
        self.assertEqual(code, cli.EXIT_OK, err)
        self.assertEqual(data["write"]["outcome"], "confirmed")
        self.assertIn("About to send", err)

    def test_profile_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "current.json")
            code, _, err = run("--simulate", "profile", "capture", "Current", "--out", str(path))
            self.assertEqual(code, cli.EXIT_OK, err)
            self.assertEqual(json.loads(path.read_text())["name"], "Current")
            self.assertEqual(run("profile", "check", str(path))[0], cli.EXIT_OK)
            self.assertEqual(run("--simulate", "profile", "compare", str(path))[0], cli.EXIT_OK)
            code, data, _ = run_json("--simulate", "profile", "plan", str(path))
            self.assertEqual(code, cli.EXIT_OK)

            edited = json.loads(path.read_text())
            for item in edited["settings"]:
                if item["key"] == "h_shift":
                    item["value"] = 22
            path.write_text(json.dumps(edited))
            code, text, _ = run("--simulate", "profile", "plan", str(path))
            self.assertEqual(code, cli.EXIT_OK)
            self.assertIn("h_shift", text)
            self.assertEqual(run("--simulate", "profile", "apply", str(path))[0], cli.EXIT_REFUSED)
            recovery = Path(folder, "recovery.json")
            code, text, err = run("--simulate", "profile", "apply", str(path), "--enable-writes", "--yes",
                                  "--recovery-out", str(recovery))
            self.assertEqual(code, cli.EXIT_OK, text + err)
            saved = json.loads(recovery.read_text())
            self.assertEqual([(item["key"], item["value"]) for item in saved["settings"]], [("h_shift", 72)])

            code, data, err = run_json(
                "--simulate", "profile", "apply", str(path), "--enable-writes", "--yes",
                "--recovery-out", str(recovery),
            )
            self.assertEqual(code, cli.EXIT_FAILED, err)
            self.assertEqual(data["report"]["outcome"], "not_sent")
            self.assertIn("recovery snapshot could not be kept", data["report"]["detail"])
            self.assertEqual(json.loads(recovery.read_text()), saved)

            broken = Path(folder, "broken.json")
            broken.write_text("{}")
            self.assertEqual(run("profile", "check", str(broken))[0], cli.EXIT_USAGE)

    def test_resolution_export_and_diff(self):
        with tempfile.TemporaryDirectory() as folder:
            first, second = Path(folder, "a.json"), Path(folder, "b.json")
            code, _, err = run("--simulate", "resolutions", "export", "--out", str(first), "--yes")
            self.assertEqual(code, cli.EXIT_REFUSED)
            self.assertIn("--allow-selector", err)
            self.assertFalse(first.exists())
            code, _, err = run("--simulate", "resolutions", "export", "--out", str(first), "--allow-selector",
                               "--yes")
            self.assertEqual(code, cli.EXIT_OK, err)
            self.assertEqual(len(json.loads(first.read_text())["entries"]), 6)
            run("--simulate", "resolutions", "export", "--out", str(second), "--allow-selector", "--yes",
                "--ids", "1-3")
            self.assertEqual(run("resolutions", "diff", str(first), str(first))[0], cli.EXIT_OK)
            code, data, _ = run_json("resolutions", "diff", str(first), str(second))
            self.assertEqual(code, cli.EXIT_FAILED)
            self.assertEqual(run("--simulate", "resolutions", "count")[0], cli.EXIT_OK)


if __name__ == "__main__":
    unittest.main()
