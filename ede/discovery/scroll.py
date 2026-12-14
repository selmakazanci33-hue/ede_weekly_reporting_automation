"""Controlled scrolling so below-the-fold widgets issue their queries.

Scrolls with the mouse wheel at the viewport centre (Sisense dashboards scroll
inside a layout container, not the window), waits for query traffic to go
quiet after each step, and stops as soon as both target widgets are observed,
the page stops moving, or the step limit is reached.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

from ede.config import ScrollSettings

logger = logging.getLogger(__name__)

SCROLL_POSITION_JS = """() => {
  let total = Math.round(window.scrollY || 0);
  for (const el of document.querySelectorAll('*')) {
    if (el.scrollHeight > el.clientHeight + 1 && el.scrollTop > 0) total += Math.round(el.scrollTop);
  }
  return total;
}"""
POLL_SECONDS = 0.25
STALL_STEPS = 2


def wait_for_quiet(observer: Any, quiet_ms: int, max_wait_ms: int,
                   sleep: Callable[[float], None] = time.sleep,
                   clock: Callable[[], float] = time.monotonic) -> bool:
    deadline = clock() + max_wait_ms / 1000
    while True:
        if observer.in_flight() == 0 and observer.seconds_since_activity() >= quiet_ms / 1000:
            return True
        if clock() >= deadline:
            return False
        sleep(POLL_SECONDS)


def _position(page: Any) -> int | None:
    try:
        value = page.evaluate(SCROLL_POSITION_JS)
        return int(value) if isinstance(value, (int, float)) else None
    except Exception:
        return None


def controlled_scroll(page: Any, observer: Any, settings: ScrollSettings, until: Callable[[], bool],
                      sleep: Callable[[float], None] = time.sleep,
                      clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    quiet_waits_timed_out = 0
    if not wait_for_quiet(observer, settings.quiet_ms, settings.max_wait_per_step_ms, sleep, clock):
        quiet_waits_timed_out += 1
    viewport = page.viewport_size or {"width": 1280, "height": 720}
    page.mouse.move(viewport["width"] / 2, viewport["height"] / 2)

    steps = 0
    stalled = 0
    stop_reason = "MAX_STEPS"
    previous = _position(page)
    while True:
        if until():
            stop_reason = "TARGETS_OBSERVED"
            break
        if steps >= settings.max_steps:
            break
        page.mouse.wheel(0, settings.step_pixels)
        steps += 1
        if not wait_for_quiet(observer, settings.quiet_ms, settings.max_wait_per_step_ms, sleep, clock):
            quiet_waits_timed_out += 1
        current = _position(page)
        if current is not None and current == previous:
            stalled += 1
            if stalled >= STALL_STEPS:
                stop_reason = "TARGETS_OBSERVED" if until() else "END_OF_PAGE"
                break
        else:
            stalled = 0
        previous = current
        logger.info("Scroll step %d/%d; JAQL requests observed so far: %d",
                    steps, settings.max_steps, len(observer.jaql_requests()))
    logger.info("Scrolling stopped: %s after %d step(s)", stop_reason, steps)
    return {"steps": steps, "max_steps": settings.max_steps, "step_pixels": settings.step_pixels,
            "stop_reason": stop_reason, "quiet_waits_timed_out": quiet_waits_timed_out}
