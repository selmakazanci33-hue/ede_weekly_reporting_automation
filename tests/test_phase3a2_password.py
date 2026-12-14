"""Phase 3A.2: hidden password prompt, empty-submission handling, single stdin reader.

These are automated simulations: a fake ``msvcrt`` delivers keystrokes (a paste arrives as individual characters,
as the Windows console delivers it) and fake readers stand in for ``getpass``. They do not replace a manual
clipboard paste in the Windows PyCharm terminal.
"""

import ast
import contextlib
import getpass
import io
import tempfile
import threading
import time
import unittest
import warnings
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from ede import cli, console
from ede.config import load_settings
from ede.discovery.scroll import interactive_observe
from ede.sisense import auth as auth_module
from ede.sisense.auth import SisenseAuthenticator
from ede.sisense.models import AuthenticationError
from tests.fixtures.synthetic import DASHBOARD_URL

SECRET = "  S3cr3t! pass word\t"
PACKAGE = Path(__file__).resolve().parents[1] / "ede"


class FakeMsvcrt:
    def __init__(self, pending="", keys=""):
        self.pending = list(pending)
        self.keys = list(keys)
        self.output = []

    def kbhit(self):
        return bool(self.pending)

    def getwch(self):
        if self.pending:
            return self.pending.pop(0)
        if not self.keys:
            raise AssertionError("prompt kept waiting for more input")
        return self.keys.pop(0)

    def putwch(self, ch):
        self.output.append(ch)


def windows_read(fake, prompt=console.PASSWORD_PROMPT):
    return console._windows_read_hidden(prompt, fake, fake.putwch)


class ScriptedReader:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts = []
        self.stdin_owned = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        self.stdin_owned.append(console.stdin_in_use())
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


class PromptSecretTests(unittest.TestCase):
    def test_empty_submission_reprompts_then_accepts(self):
        reader, notices = ScriptedReader("", SECRET), []
        self.assertEqual(console.prompt_secret(reader, notices.append), SECRET)
        self.assertEqual(reader.prompts, [console.PASSWORD_PROMPT] * 2)
        self.assertEqual(notices, [console.EMPTY_PASSWORD_MESSAGE])
        self.assertEqual(console.PASSWORD_PROMPT, "Sisense password (paste or type, then press Enter): ")
        self.assertEqual(console.EMPTY_PASSWORD_MESSAGE, "Password cannot be empty. Please try again.")

    def test_password_is_returned_unchanged(self):
        for value in (SECRET, " ", "p", "ünïcødé-密码", "a" * 512):
            self.assertEqual(console.prompt_secret(ScriptedReader(value), lambda _: None), value)

    def test_never_returns_empty(self):
        reader = ScriptedReader(*([""] * console.MAX_PASSWORD_ATTEMPTS))
        with self.assertRaises(console.SecureInputUnavailable):
            console.prompt_secret(reader, lambda _: None)
        self.assertEqual(len(reader.prompts), console.MAX_PASSWORD_ATTEMPTS)
        self.assertFalse(console.stdin_in_use())

    def test_stdin_is_owned_during_the_prompt_and_released_after(self):
        reader = ScriptedReader("", "pw")
        console.prompt_secret(reader, lambda _: None)
        self.assertEqual(reader.stdin_owned, [True, True])
        self.assertFalse(console.stdin_in_use())

    def test_ctrl_c_propagates_and_releases_stdin(self):
        with self.assertRaises(KeyboardInterrupt):
            console.prompt_secret(ScriptedReader(KeyboardInterrupt()), lambda _: None)
        self.assertFalse(console.stdin_in_use())

    def test_no_concurrent_reader(self):
        reader = ScriptedReader("pw")
        with console.exclusive_stdin("the interactive Enter prompt"), \
                mock.patch.object(console, "STDIN_HANDOFF_SECONDS", 0.05):
            with self.assertRaises(console.StdinBusy) as caught:
                console.prompt_secret(reader, lambda _: None)
        self.assertEqual(reader.prompts, [])
        self.assertIn("interactive Enter prompt", str(caught.exception))


class WindowsReaderTests(unittest.TestCase):
    def test_pending_line_end_is_discarded_before_the_prompt(self):
        fake = FakeMsvcrt(pending="\n", keys="pw\r")
        self.assertEqual(windows_read(fake), "pw")

    def test_paste_arrives_as_characters_and_submits_only_on_enter(self):
        fake = FakeMsvcrt(keys=SECRET + "\r")
        self.assertEqual(windows_read(fake), SECRET)
        with self.assertRaises(AssertionError):
            windows_read(FakeMsvcrt(keys="pasted-without-enter"))

    def test_paste_starting_with_a_line_end_is_still_captured(self):
        fake = FakeMsvcrt(keys="\r\n" + SECRET + "\r")
        self.assertEqual(windows_read(fake), SECRET)
        output = "".join(fake.output)
        self.assertEqual(output.count(console.EMPTY_PASSWORD_MESSAGE), 1, "CR+LF is one Enter")
        self.assertEqual(output.count(console.PASSWORD_PROMPT), 2)

    def test_empty_enter_never_submits(self):
        fake = FakeMsvcrt(keys="\r\b\npw\r")
        self.assertEqual(windows_read(fake), "pw")
        with self.assertRaises(console.SecureInputUnavailable) as caught:
            windows_read(FakeMsvcrt(keys="\r" * console.MAX_PASSWORD_ATTEMPTS))
        self.assertNotIn("pw", str(caught.exception))

    def test_trailing_lf_of_a_crlf_enter_does_not_reach_the_next_prompt(self):
        self.assertEqual(windows_read(FakeMsvcrt(keys="a\r")), "a")
        self.assertEqual(windows_read(FakeMsvcrt(pending="\n", keys="pw\r")), "pw")

    def test_special_keys_backspace_and_raw_ctrl_v(self):
        fake = FakeMsvcrt(keys="\x00Hab\xe0Kc\bd\x16\x16e\r")
        self.assertEqual(windows_read(fake), "abde")
        output = "".join(fake.output)
        self.assertEqual(output.count(console.CTRL_V_HINT), 1)

    def test_ctrl_c_raises_keyboard_interrupt(self):
        with self.assertRaises(KeyboardInterrupt):
            windows_read(FakeMsvcrt(keys="ab\x03"))

    def test_password_is_never_echoed(self):
        fake = FakeMsvcrt(keys="Zq9#secret\r")
        windows_read(fake)
        output = "".join(fake.output)
        self.assertIn(console.PASSWORD_PROMPT, output)
        for ch in "Zq9#":
            self.assertNotIn(ch, output.replace(console.PASSWORD_PROMPT, ""))

    def test_windows_without_a_console_fails_closed(self):
        fake = FakeMsvcrt(keys="pw\r")
        stdin = mock.Mock()
        stdin.isatty.return_value = False
        with mock.patch.object(console.os, "name", "nt"), mock.patch.dict("sys.modules", {"msvcrt": fake}), \
                mock.patch.object(console.sys, "stdin", stdin), mock.patch.object(console.sys, "__stdin__", stdin):
            reader = console.default_hidden_reader()
            with self.assertRaises(console.SecureInputUnavailable) as caught:
                reader(console.PASSWORD_PROMPT)
        self.assertIn("Emulate terminal", str(caught.exception))
        self.assertEqual(fake.keys, list("pw\r"), "no key was read")

    def test_windows_console_reader_is_used_on_a_real_console(self):
        fake = FakeMsvcrt(pending="\n", keys="pw\r")
        stdin = mock.Mock()
        stdin.isatty.return_value = True
        with mock.patch.object(console.os, "name", "nt"), mock.patch.dict("sys.modules", {"msvcrt": fake}), \
                mock.patch.object(console.sys, "stdin", stdin), mock.patch.object(console.sys, "__stdin__", stdin):
            self.assertEqual(console.default_hidden_reader()(console.PASSWORD_PROMPT), "pw")


class PosixReaderTests(unittest.TestCase):
    def test_visible_fallback_is_refused(self):
        visible = []

        def fallback_getpass(prompt, stream=None):
            warnings.warn("Can not control echo on the terminal.", getpass.GetPassWarning, stacklevel=2)
            visible.append("read")
            return "visible"

        with self.assertRaises(console.SecureInputUnavailable):
            console._posix_read_hidden(console.PASSWORD_PROMPT, fallback_getpass)
        self.assertEqual(visible, [])

    def test_hidden_getpass_result_is_unchanged(self):
        self.assertEqual(console._posix_read_hidden("p: ", lambda prompt: SECRET), SECRET)


class FakeField:
    def __init__(self):
        self.first = self
        self.filled = []
        self.pressed = []

    def wait_for(self, **_kwargs):
        return None

    def fill(self, value, timeout=None):
        self.filled.append(value)

    def press(self, key, timeout=None):
        self.pressed.append(key)

    def click(self, timeout=None):
        return None

    def is_visible(self):
        return False


class FakeLoginPage:
    url = DASHBOARD_URL

    def __init__(self):
        self.fields = {}

    def locator(self, selector):
        return self.fields.setdefault(selector, FakeField())

    def expect_event(self, *_args, **_kwargs):
        return contextlib.nullcontext()

    def wait_for_timeout(self, _ms):
        return None


class AuthenticatorPromptTests(unittest.TestCase):
    def setUp(self):
        env = {"EDE_DASHBOARD_URL": DASHBOARD_URL, "SISENSE_LOGIN_EMAIL_SELECTOR": "#email",
               "SISENSE_EMAIL": "operator@example.org"}
        self.settings = load_settings(environ=env, project_root=Path(tempfile.mkdtemp()))

    def authenticator(self, prompt):
        auth = SisenseAuthenticator(playwright=None, settings=self.settings, password_prompt=prompt,
                                    sleep=lambda _: None)
        auth._dashboard_ready = lambda page: True
        return auth

    def test_login_fills_the_exact_password_after_an_empty_submission(self):
        reader = ScriptedReader("", SECRET)
        page = FakeLoginPage()
        with self.assertLogs("ede", level="DEBUG") as logs, redirect_stdout(io.StringIO()):
            self.authenticator(lambda: console.prompt_secret(reader, lambda _: None))._login(page)
        self.assertEqual(page.fields[self.settings.login_selectors.password].filled, [SECRET])
        self.assertEqual(page.fields["#email"].filled, ["operator@example.org"])
        self.assertNotIn(SECRET.strip(), "\n".join(logs.output))

    def test_unavailable_or_busy_input_fails_safely_without_the_password(self):
        for error in (console.SecureInputUnavailable("hidden input unavailable"), console.StdinBusy("busy")):
            def prompt(error=error):
                raise error
            page = FakeLoginPage()
            with self.assertRaises(AuthenticationError) as caught:
                self.authenticator(prompt)._login(page)
            self.assertEqual(page.fields[self.settings.login_selectors.password].filled, [])
            self.assertIsNone(caught.exception.__cause__)

    def test_expired_saved_session_recovers_through_the_prompt(self):
        self.settings.storage_state_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings.storage_state_path.write_text("{}", encoding="utf-8")
        page = FakeLoginPage()
        context = mock.Mock()
        context.new_page.return_value = page
        browser = mock.Mock()
        reader = ScriptedReader("", "pw")
        auth = self.authenticator(lambda: console.prompt_secret(reader, lambda _: None))
        with mock.patch.object(auth_module, "launch_browser", return_value=browser), \
                mock.patch.object(auth, "_new_context", return_value=context), \
                mock.patch.object(auth, "_open_dashboard", side_effect=["dashboard", "login"]), \
                mock.patch.object(auth, "_is_authenticated", side_effect=[False, True]), \
                mock.patch.object(auth, "_save_state") as save:
            session = auth.open_session()
        self.assertFalse(session.reused_saved_state)
        self.assertFalse(self.settings.storage_state_path.exists(), "expired state discarded")
        self.assertEqual(len(reader.prompts), 2)
        save.assert_called_once()

    def test_ctrl_c_during_the_prompt_closes_the_browser(self):
        browser = mock.Mock()
        auth = self.authenticator(lambda: console.prompt_secret(ScriptedReader(KeyboardInterrupt()), lambda _: None))
        with mock.patch.object(auth_module, "launch_browser", return_value=browser), \
                mock.patch.object(auth, "_new_context", return_value=mock.Mock(new_page=lambda: FakeLoginPage())), \
                mock.patch.object(auth, "_open_dashboard", return_value="login"), \
                mock.patch.object(auth, "_capture_failure") as capture:
            with self.assertRaises(KeyboardInterrupt):
                auth.open_session()
        browser.close.assert_called_once()
        capture.assert_not_called()


class InteractiveReaderTests(unittest.TestCase):
    def test_interactive_enter_owns_stdin_while_waiting(self):
        owned = []
        observer = mock.Mock(jaql_requests=lambda: [])
        result = interactive_observe(lambda _s: None, observer, 5, "Press Enter",
                                     input_fn=lambda _p: owned.append(console.stdin_in_use()) or "")
        self.assertEqual(result["ended_by"], "ENTER")
        self.assertEqual(owned, [True])
        self.assertFalse(console.stdin_in_use())

    def test_interactive_reader_never_competes_with_the_password_prompt(self):
        calls, ticks = [], iter(range(1000))
        observer = mock.Mock(jaql_requests=lambda: [])
        with console.exclusive_stdin("the password prompt"):
            with self.assertLogs("ede", level="WARNING"):
                result = interactive_observe(lambda _s: time.sleep(console.STDIN_HANDOFF_SECONDS / 2), observer, 4,
                                             "Press Enter",
                                             input_fn=lambda p: calls.append(p) or "", clock=lambda: next(ticks))
        self.assertEqual((result["ended_by"], calls), ("TIMEOUT", []))


class CliCancellationTests(unittest.TestCase):
    def test_ctrl_c_exits_cleanly(self):
        out = io.StringIO()
        with mock.patch.dict("os.environ", {"EDE_DASHBOARD_URL": DASHBOARD_URL}, clear=True), \
                mock.patch("ede.config.load_dotenv", lambda *a, **k: None), mock.patch("ede.cli.configure_logging"), \
                mock.patch("ede.discovery.check_connection.run_check_connection", side_effect=KeyboardInterrupt), \
                redirect_stdout(out), self.assertLogs("ede", level="WARNING"):
            code = cli.main(["check-connection"])
        self.assertEqual(code, cli.EXIT_CANCELLED)
        self.assertIn("Cancelled by the operator", out.getvalue())


class StaticSafetyTests(unittest.TestCase):
    def test_no_clipboard_access_and_no_visible_password_input(self):
        for path in (PACKAGE / "console.py", PACKAGE / "sisense" / "auth.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, (ast.Import,
                        ast.ImportFrom)) for alias in node.names}
            imported |= {node.module.split(".")[0] for node in ast.walk(tree)
                         if isinstance(node, ast.ImportFrom) and node.module}
            for forbidden in ("pyperclip", "tkinter", "win32clipboard", "ctypes", "subprocess"):
                self.assertNotIn(forbidden, imported, path.name)
            calls = {node.func.id for node in ast.walk(tree) if isinstance(node, ast.Call)
                     and isinstance(node.func, ast.Name)}
            self.assertNotIn("input", calls, f"{path.name} must not read the password with input()")
        self.assertNotIn("getpass.getpass(", (PACKAGE / "sisense" / "auth.py").read_text(encoding="utf-8"))

    def test_one_stdin_lock_shared_by_all_readers(self):
        self.assertIsInstance(console._stdin_lock, type(threading.Lock()))
        scroll = (PACKAGE / "discovery" / "scroll.py").read_text(encoding="utf-8")
        self.assertIn("exclusive_stdin(", scroll)

    def test_password_never_in_exception_text(self):
        reader = ScriptedReader(*([""] * console.MAX_PASSWORD_ATTEMPTS))
        with self.assertRaises(console.SecureInputUnavailable) as caught:
            console.prompt_secret(reader, lambda _: None)
        self.assertNotIn(SECRET.strip(), str(caught.exception))


if __name__ == "__main__":
    unittest.main()
