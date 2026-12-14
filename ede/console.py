"""Terminal input: one stdin reader at a time, and a hidden password prompt.

Windows ``getpass`` reads keys with ``msvcrt.getwch`` and ends at the first
``\\r`` or ``\\n`` already in the console input buffer, without discarding
type-ahead (POSIX ``getpass`` flushes it with ``TCSAFLUSH``). A stray line end
queued before the prompt (for example the second half of a CR+LF Enter, or a
line end delivered ahead of pasted text) therefore submits an empty password at
once. This prompt discards pending console input first, skips special-key
codes, never accepts an empty password (it asks again), and never falls back to
visible input: if hidden input is unavailable it stops with instructions.

On Windows an Enter on an empty line shows the message and keeps reading without discarding input, so a
paste that begins with a line end is still captured.

The password is returned unchanged (no trimming). It is never echoed, logged,
or included in an exception, and the clipboard is never read.
"""

from __future__ import annotations

import os
import sys
import threading
import warnings
from contextlib import contextmanager
from typing import Any, Callable, Iterator

PASSWORD_PROMPT = "Sisense password (paste or type, then press Enter): "
EMPTY_PASSWORD_MESSAGE = "Password cannot be empty. Please try again."
MAX_PASSWORD_ATTEMPTS = 5
STDIN_HANDOFF_SECONDS = 1.0
CTRL_V_HINT = ("Ctrl+V reached the prompt as a key instead of a paste. Paste with right-click or "
               "Shift+Insert (or enable paste with Ctrl+V in the terminal settings), then press Enter.")

_stdin_lock = threading.Lock()
_stdin_purpose: list[str] = []


class SecureInputUnavailable(RuntimeError):
    """Hidden input is not possible in this terminal; the password is never read visibly."""


class StdinBusy(RuntimeError):
    """Another reader owns stdin; reading concurrently would split the operator's keystrokes."""


@contextmanager
def exclusive_stdin(purpose: str, wait_seconds: float = 0) -> Iterator[None]:
    acquired = _stdin_lock.acquire(timeout=wait_seconds) if wait_seconds > 0 else _stdin_lock.acquire(blocking=False)
    if not acquired:
        owner = _stdin_purpose[0] if _stdin_purpose else "another reader"
        raise StdinBusy(f"Terminal input is already in use by {owner}")
    _stdin_purpose[:] = [purpose]
    try:
        yield
    finally:
        _stdin_purpose.clear()
        _stdin_lock.release()


def stdin_in_use() -> bool:
    return _stdin_lock.locked()


def _windows_read_hidden(prompt: str, console: Any, write: Callable[[str], None],
                         max_attempts: int = MAX_PASSWORD_ATTEMPTS) -> str:
    """Read one hidden line; an Enter on an empty line warns and keeps reading so a paste that
    begins with a line end still lands in the password instead of being discarded."""
    while console.kbhit():
        console.getwch()
    write(prompt)
    chars: list[str] = []
    hinted = False
    empty_enters = 0
    previous = ""
    while True:
        c = console.getwch()
        if c == "\n" and previous == "\r":
            previous = c
            continue
        previous = c
        if c in ("\r", "\n"):
            if chars:
                break
            empty_enters += 1
            if empty_enters >= max_attempts:
                write("\n")
                raise SecureInputUnavailable(f"No password entered after {max_attempts} attempts")
            write("\n" + EMPTY_PASSWORD_MESSAGE + "\n" + prompt)
            continue
        if c == "\x03":
            write("\n")
            raise KeyboardInterrupt
        if c in ("\x00", "\xe0"):
            console.getwch()
            continue
        if c == "\b":
            if chars:
                chars.pop()
            continue
        if c == "\x16":
            if not hinted:
                write("\n" + CTRL_V_HINT + "\n" + prompt)
                hinted = True
            continue
        chars.append(c)
    write("\n")
    return "".join(chars)


def _posix_read_hidden(prompt: str, getpass_fn: Callable[..., str]) -> str:
    import getpass

    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass_fn(prompt)
        except getpass.GetPassWarning:
            raise SecureInputUnavailable(_unavailable_message()) from None


def _unavailable_message() -> str:
    return ("Hidden password input is not available in this console. Run the command in a real terminal "
            "(PowerShell, Windows Terminal, or the PyCharm Terminal tab; in a PyCharm Run configuration enable "
            "'Emulate terminal in output console'). The password is never read with visible input.")


def default_hidden_reader() -> Callable[[str], str]:
    if os.name == "nt":
        import msvcrt

        def read(prompt: str) -> str:
            if not sys.stdin or sys.stdin is not sys.__stdin__ or not sys.stdin.isatty():
                raise SecureInputUnavailable(_unavailable_message())
            return _windows_read_hidden(prompt, msvcrt, _console_writer(msvcrt))
        return read

    import getpass
    return lambda prompt: _posix_read_hidden(prompt, getpass.getpass)


def _console_writer(console: Any) -> Callable[[str], None]:
    def write(text: str) -> None:
        for ch in text:
            console.putwch(ch)
    return write


def prompt_secret(read_hidden: Callable[[str], str] | None = None,
                  notify: Callable[[str], None] | None = None,
                  prompt: str = PASSWORD_PROMPT, max_attempts: int = MAX_PASSWORD_ATTEMPTS) -> str:
    """Ask until a non-empty password is entered; Ctrl+C propagates as KeyboardInterrupt."""
    read_hidden = read_hidden or default_hidden_reader()
    notify = notify or (lambda message: print(message, file=sys.stderr, flush=True))
    with exclusive_stdin("the password prompt", wait_seconds=STDIN_HANDOFF_SECONDS):
        for _ in range(max_attempts):
            secret = read_hidden(prompt)
            if secret:
                return secret
            notify(EMPTY_PASSWORD_MESSAGE)
    raise SecureInputUnavailable(f"No password entered after {max_attempts} attempts")
