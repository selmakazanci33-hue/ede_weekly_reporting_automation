"""Controlled scrolling and bounded observation windows.

Playwright's sync API delivers network events only while the main flow is
inside a Playwright call, so every wait here goes through a *pump*
(``page.wait_for_timeout``), never ``time.sleep`` or a blocking ``input()``.

Each scroll step dwells for a minimum time and then waits until no query has
been active for the quiet period, measured from the start of the wait, so a
stale "last activity" can never satisfy it instantly.

After the page-level vertical scroll, the target widget's own nested scroll
containers are swept left to right and top to bottom, and the request counters
before and after each sweep show whether that scrolling triggered queries.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Iterable

from ede.config import ScrollSettings
from ede.console import STDIN_HANDOFF_SECONDS, StdinBusy, exclusive_stdin

logger = logging.getLogger(__name__)

Pump = Callable[[float], None]

POLL_SECONDS = 0.25
STALL_STEPS = 2
INTERACTIVE_POLL_SECONDS = 0.5

# Scrolls the dashboard's main scroll container (the scrollable element with the
# largest scrollable height that spans at least half the viewport width), falling
# back to the document. Changes only the scroll position; issues no request.
SCROLL_STEP_JS = """(pixels) => {
  const vw = window.innerWidth || document.documentElement.clientWidth;
  let best = null;
  for (const el of document.querySelectorAll('*')) {
    if (el.scrollHeight <= el.clientHeight + 20 || el.clientHeight < 150) continue;
    if (el.clientWidth < vw * 0.5) continue;
    const oy = getComputedStyle(el).overflowY;
    if (oy !== 'auto' && oy !== 'scroll' && oy !== 'overlay') continue;
    if (!best || el.scrollHeight > best.scrollHeight) best = el;
  }
  const el = best || document.scrollingElement || document.documentElement;
  const before = Math.round(el.scrollTop);
  const max = Math.max(0, el.scrollHeight - el.clientHeight);
  el.scrollTo({top: Math.min(before + pixels, max), behavior: 'instant'});
  const after = Math.round(el.scrollTop);
  return {before: before, position: after, max: Math.round(max), moved: after > before,
          at_end: after >= max - 2, container: best ? el.tagName.toLowerCase() : 'document',
          client_size: el.clientHeight, scroll_size: el.scrollHeight,
          horizontal_overflow: el.scrollWidth > el.clientWidth + 2};
}"""
SCROLL_POSITION_JS = """() => {
  let total = Math.round(window.scrollY || 0);
  for (const el of document.querySelectorAll('*')) {
    if (el.scrollHeight > el.clientHeight + 1 && el.scrollTop > 0) total += Math.round(el.scrollTop);
  }
  return total;
}"""
WIDGET_SELECTORS = ('[widgetid="{id}"]', '[data-widget-id="{id}"]', '[data-oid="{id}"]')


def page_pump(page: Any) -> Pump:
    """Wait while letting Playwright deliver browser events to the observer."""
    def pump(seconds: float) -> None:
        page.wait_for_timeout(max(1, int(seconds * 1000)))
    return pump


def wait_for_quiet(observer: Any, quiet_ms: int, max_wait_ms: int,
                   sleep: Pump = time.sleep,
                   clock: Callable[[], float] = time.monotonic,
                   min_wait_ms: int = 0) -> bool:
    """Wait at least ``min_wait_ms``, then until no query is in flight and none was active for ``quiet_ms``.

    ``sleep`` must be a Playwright pump in live sessions. Returns False when the bound is reached first.
    """
    start = clock()
    deadline = start + max(max_wait_ms, min_wait_ms) / 1000
    while True:
        now = clock()
        quiet_for = min(observer.seconds_since_activity(), now - start)
        if (now - start >= min_wait_ms / 1000 and observer.in_flight() == 0
                and quiet_for >= quiet_ms / 1000):
            return True
        if now >= deadline:
            return False
        sleep(POLL_SECONDS)


def _position(page: Any) -> int | None:
    try:
        value = page.evaluate(SCROLL_POSITION_JS)
        return int(value) if isinstance(value, (int, float)) else None
    except Exception:
        return None


def _scroll_step(page: Any, pixels: int) -> dict[str, Any] | None:
    try:
        result = page.evaluate(SCROLL_STEP_JS, pixels)
    except Exception:
        return None
    return result if isinstance(result, dict) and "position" in result else None


def _scroll_to_widgets(page: Any, widget_ids: Iterable[str], timeout_ms: int) -> list[str]:
    found = []
    for widget_id in widget_ids:
        for template in WIDGET_SELECTORS:
            try:
                locator = page.locator(template.format(id=widget_id)).first
                if locator.count() == 0:
                    continue
                locator.scroll_into_view_if_needed(timeout=timeout_ms)
                found.append(widget_id)
                break
            except Exception:
                continue
    return found


def controlled_scroll(page: Any, observer: Any, settings: ScrollSettings, until: Callable[[], bool],
                      sleep: Pump | None = None, clock: Callable[[], float] = time.monotonic,
                      target_widget_ids: Iterable[str] = ()) -> dict[str, Any]:
    pump = sleep or page_pump(page)

    def settle() -> bool:
        return wait_for_quiet(observer, settings.quiet_ms, settings.max_wait_per_step_ms, pump, clock,
                              min_wait_ms=settings.min_wait_per_step_ms)

    started = clock()
    quiet_waits_timed_out = 0
    summary: dict[str, Any] = {"max_steps": settings.max_steps, "step_pixels": settings.step_pixels,
                               "min_wait_per_step_ms": settings.min_wait_per_step_ms,
                               "quiet_ms": settings.quiet_ms}

    targets = [wid for wid in target_widget_ids if wid]
    if targets and not until():
        found = _scroll_to_widgets(page, targets, settings.max_wait_per_step_ms)
        summary["target_widget_elements_found"] = len(found)
        summary["target_widget_ids_scrolled_into_view"] = found
        if found and not settle():
            quiet_waits_timed_out += 1

    steps = 0
    stalled = 0
    stop_reason = "MAX_STEPS"
    mode = None
    container = None
    previous = _position(page)
    while True:
        if until():
            stop_reason = "TARGETS_OBSERVED"
            break
        if steps >= settings.max_steps:
            break
        result = _scroll_step(page, settings.step_pixels)
        steps += 1
        if result is not None:
            mode = "container"
            container = result.get("container")
            summary["page_vertical_position"] = result.get("position")
            summary["page_vertical_max"] = result.get("max")
            summary["page_container_visible_height"] = result.get("client_size")
            summary["page_container_horizontal_overflow"] = result.get("horizontal_overflow")
            if not result.get("moved") and result.get("at_end"):
                if not settle():
                    quiet_waits_timed_out += 1
                stop_reason = "TARGETS_OBSERVED" if until() else "END_OF_PAGE"
                break
        else:
            mode = "mouse_wheel"
            try:
                viewport = page.viewport_size or {"width": 1280, "height": 720}
                page.mouse.move(viewport["width"] / 2, viewport["height"] / 2)
                page.mouse.wheel(0, settings.step_pixels)
            except Exception:
                stop_reason = "SCROLL_UNAVAILABLE"
                break
        if not settle():
            quiet_waits_timed_out += 1
        if mode == "mouse_wheel":
            current = _position(page)
            if current is not None and current == previous:
                stalled += 1
                if stalled >= STALL_STEPS:
                    stop_reason = "TARGETS_OBSERVED" if until() else "END_OF_PAGE"
                    break
            else:
                stalled = 0
            previous = current
        logger.info("Vertical scroll step %d/%d: position %s of %s; JAQL requests observed so far: %d",
                    steps, settings.max_steps, summary.get("page_vertical_position"),
                    summary.get("page_vertical_max"), len(observer.jaql_requests()))
    elapsed = clock() - started
    logger.info("Scrolling stopped: %s after %d step(s) in %.1f sec", stop_reason, steps, elapsed)
    summary.update({"steps": steps, "stop_reason": stop_reason, "scroll_mode": mode, "scroll_container": container,
                    "quiet_waits_timed_out": quiet_waits_timed_out, "elapsed_seconds": round(elapsed, 1)})
    return summary


# Lists scrollable elements on both axes: inside the target widget (located by id,
# or by an exact title match evaluated in the browser) and, separately, on the page.
# A candidate widget element that contains an excluded widget (EDE Details) is
# rejected, so consumer-level tables are never swept.
# Returns geometry, tag and CSS class names only, never text content. Each element is
# tagged with data-ede-scroll so later steps can address it; nothing else changes.
SCROLL_INVENTORY_JS = """(args) => {
  const ids = args.widget_ids || [];
  const title = (args.title || '').trim().toLowerCase();
  const sel = '[widgetid="ID"], [data-widget-id="ID"], [data-oid="ID"]';
  const widgetSel = 'widget, [widgetid], [data-widget-id], [data-oid], .widget';
  for (const el of document.querySelectorAll('[data-ede-scroll]')) el.removeAttribute('data-ede-scroll');
  const overflowing = (v) => v === 'auto' || v === 'scroll' || v === 'overlay';
  const axes = (el) => {
    const cs = getComputedStyle(el);
    return {x: overflowing(cs.overflowX) && el.scrollWidth > el.clientWidth + 2 && el.clientWidth > 50,
            y: overflowing(cs.overflowY) && el.scrollHeight > el.clientHeight + 2 && el.clientHeight > 50};
  };
  const leafWithTitle = (scope, text) => [...scope.querySelectorAll('*')].find(
    (el) => !el.children.length && (el.textContent || '').trim().toLowerCase() === text);
  const excludedTitles = (args.exclude_titles || []).map((t) => t.trim().toLowerCase()).filter(Boolean);
  const excludedRoots = [];
  for (const id of args.exclude_ids || []) {
    const el = document.querySelector(sel.split('ID').join(id));
    if (el) excludedRoots.push(el);
  }
  const containsExcluded = (el) => excludedRoots.some((x) => el === x || el.contains(x) || x.contains(el))
    || excludedTitles.some((t) => leafWithTitle(el, t));
  const roots = [];
  let locatedBy = null;
  let rejected = 0;
  for (const id of ids) {
    const el = document.querySelector(sel.split('ID').join(id));
    if (!el || roots.includes(el)) continue;
    if (containsExcluded(el)) { rejected++; continue; }
    roots.push(el); locatedBy = 'widget_id';
  }
  if (!roots.length && title) {
    const leaf = leafWithTitle(document.body, title);
    if (leaf) {
      let root = leaf.closest(widgetSel);
      if (root && containsExcluded(root)) { rejected++; root = null; }
      if (!root) {
        root = leaf;
        for (let i = 0; i < 8 && root.parentElement; i++) {
          if (containsExcluded(root.parentElement)) break;
          root = root.parentElement;
          if ([...root.querySelectorAll('*')].some((d) => axes(d).x)) break;
        }
      }
      if (root !== leaf && !containsExcluded(root)) { roots.push(root); locatedBy = 'title'; }
    }
  }
  const items = [];
  let n = 0;
  const describe = (el, scope) => {
    const a = axes(el);
    if (!a.x && !a.y) return;
    const key = scope + '-' + (n++);
    el.setAttribute('data-ede-scroll', key);
    const r = el.getBoundingClientRect();
    items.push({key: key, scope: scope, tag: el.tagName.toLowerCase(),
      classes: [...el.classList].filter((c) => /^[A-Za-z][\\w-]{0,40}$/.test(c)).slice(0, 3),
      x: a.x, y: a.y, client_width: el.clientWidth, client_height: el.clientHeight,
      scroll_width: el.scrollWidth, scroll_height: el.scrollHeight,
      scroll_left: Math.round(el.scrollLeft), scroll_top: Math.round(el.scrollTop),
      left: Math.round(r.left), top: Math.round(r.top)});
  };
  for (const root of roots) { describe(root, 'widget'); for (const el of root.querySelectorAll('*')) describe(el, 'widget'); }
  const inWidget = (el) => roots.some((root) => root.contains(el));
  const page = [];
  for (const el of document.querySelectorAll('body *')) if (!inWidget(el)) page.push(el);
  const before = items.length;
  for (const el of page) describe(el, 'page');
  const pageItems = items.splice(before).sort((p, q) => q.client_width * q.client_height - p.client_width * p.client_height);
  return {widget_found: roots.length > 0, widget_located_by: locatedBy, candidates_rejected_as_excluded: rejected,
          items: items.slice(0, 50).concat(pageItems.slice(0, args.limit || 15))};
}"""
# Structure of the rendered pivot inside the verified widget id only (never located by
# title, never an element containing an excluded widget). Counts tags, CSS classes,
# role and data-/aria- attribute names, and ranges of numeric values of index-like
# data- attributes (row/column/index/level names only, so a numeric data-value is never
# reported). Cell text is never read; text presence is only counted.
PIVOT_DOM_PROBE_JS = """(args) => {
  const sel = '[widgetid="ID"], [data-widget-id="ID"], [data-oid="ID"]';
  let root = null;
  for (const id of args.widget_ids || []) { root = document.querySelector(sel.split('ID').join(id)); if (root) break; }
  if (!root) return {found: false};
  for (const id of args.exclude_ids || []) {
    const x = document.querySelector(sel.split('ID').join(id));
    if (x && (root.contains(x) || x.contains(root))) return {found: false, rejected_as_excluded: true};
  }
  const bump = (o, k) => { o[k] = (o[k] || 0) + 1; };
  const tags = {}, classes = {}, attributes = {}, roles = {}, numeric = {};
  let elements = 0, textLeaves = 0;
  for (const el of root.querySelectorAll('*')) {
    elements++;
    bump(tags, el.tagName.toLowerCase());
    for (const c of el.classList) if (/^[A-Za-z][\\w-]{0,40}$/.test(c)) bump(classes, c);
    const role = el.getAttribute('role');
    if (role && /^[a-z]{1,20}$/.test(role)) bump(roles, role);
    for (const a of el.attributes) {
      if (!/^(data|aria)-[a-z0-9-]{1,40}$/.test(a.name) || a.name === 'aria-label') continue;
      bump(attributes, a.name);
      if (/^data-[a-z-]*(row|col|column|index|idx|level|depth)[a-z-]*$/.test(a.name) && /^\\d{1,6}$/.test(a.value)) {
        const n = Number(a.value);
        const s = numeric[a.name] || (numeric[a.name] = {min: n, max: n, count: 0});
        s.min = Math.min(s.min, n); s.max = Math.max(s.max, n); s.count++;
      }
    }
    if (!el.children.length && (el.textContent || '').trim().length) textLeaves++;
  }
  const top = (o, n) => Object.entries(o).sort((p, q) => q[1] - p[1]).slice(0, n).map(([k, v]) => ({name: k, count: v}));
  return {found: true, elements: elements, text_leaf_elements: textLeaves,
          tables: root.querySelectorAll('table').length, tags: top(tags, 12), classes: top(classes, 25),
          attributes: top(attributes, 25), roles: top(roles, 10),
          numeric_attributes: Object.entries(numeric).slice(0, 15).map(([k, v]) => Object.assign({name: k}, v))};
}"""
# One step on one tagged container along one axis. The step is capped at 80% of the
# visible size so lazily rendered columns/rows are never skipped.
CONTAINER_STEP_JS = """(args) => {
  const el = document.querySelector('[data-ede-scroll="' + args.key + '"]');
  if (!el) return null;
  const h = args.axis === 'x';
  const client = h ? el.clientWidth : el.clientHeight;
  const size = h ? el.scrollWidth : el.scrollHeight;
  const before = Math.round(h ? el.scrollLeft : el.scrollTop);
  const max = Math.max(0, size - client);
  const step = Math.max(1, Math.min(args.pixels, Math.floor(client * 0.8)));
  const target = Math.min(before + step, max);
  if (h) el.scrollTo({left: target, behavior: 'instant'}); else el.scrollTo({top: target, behavior: 'instant'});
  const after = Math.round(h ? el.scrollLeft : el.scrollTop);
  const r = el.getBoundingClientRect();
  return {before: before, position: after, max: Math.round(max), moved: after > before, at_end: after >= max - 2,
          client_size: client, scroll_size: size,
          center: {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)}};
}"""
CONTAINER_POSITION_JS = """(args) => {
  const el = document.querySelector('[data-ede-scroll="' + args.key + '"]');
  if (!el) return null;
  return Math.round(args.axis === 'x' ? el.scrollLeft : el.scrollTop);
}"""
CONTAINER_FIELDS = ("key", "tag", "classes", "x", "y", "client_width", "client_height", "scroll_width",
                    "scroll_height", "scroll_left", "scroll_top", "left", "top")
ACTIVITY_KEYS = ("jaql_requests_started", "same_host_tracked_requests", "websocket_frames_sent",
                 "websocket_frames_received", "sent_frames_mentioning_targets")


def _evaluate(page: Any, script: str, arg: Any) -> Any:
    try:
        return page.evaluate(script, arg)
    except Exception:
        return None


def _activity(observer: Any) -> dict[str, int]:
    counts = getattr(observer, "activity_counts", None)
    values = counts() if callable(counts) else {"jaql_requests_started": len(observer.jaql_requests())}
    return {key: int(values.get(key, 0)) for key in ACTIVITY_KEYS}


def _delta(before: dict[str, int], after: dict[str, int]) -> dict[str, int]:
    return {key: after[key] - before[key] for key in ACTIVITY_KEYS}


def scroll_effect(delta: dict[str, int]) -> str:
    """What a scroll phase caused on the network, judged from counters only."""
    if delta.get("jaql_requests_started", 0) > 0:
        return "TRIGGERED_JAQL"
    if delta.get("same_host_tracked_requests", 0) > 0:
        return "TRIGGERED_OTHER_REQUESTS"
    if delta.get("sent_frames_mentioning_targets", 0) > 0:
        return "TRIGGERED_WEBSOCKET_QUERY_FRAMES"
    if delta.get("websocket_frames_sent", 0) > 0:
        return "WEBSOCKET_FRAMES_ONLY"
    return "NO_NEW_REQUESTS"


def _combined_effect(sweeps: list[dict[str, Any]], axis: str, available: bool) -> str:
    relevant = [s for s in sweeps if s["axis"] == axis]
    if not relevant:
        return "NO_SCROLLABLE_CONTAINER" if not available else "NOT_PERFORMED"
    if not any(s["steps_moved"] for s in relevant):
        return "CONTAINER_DID_NOT_MOVE"
    total = {key: sum(s["requests_during_sweep"][key] for s in relevant) for key in ACTIVITY_KEYS}
    return scroll_effect(total)


def _wheel(page: Any, center: Any, axis: str, pixels: int) -> bool:
    try:
        page.mouse.move(center["x"], center["y"])
        if axis == "x":
            page.mouse.wheel(pixels, 0)
        else:
            page.mouse.wheel(0, pixels)
        return True
    except Exception:
        return False


def _sweep(page: Any, observer: Any, key: str, axis: str, pixels: int, max_steps: int,
           settle: Callable[[], bool], deadline: float, clock: Callable[[], float]) -> dict[str, Any]:
    label = "horizontal" if axis == "x" else "vertical"
    steps = moved_steps = timed_out = 0
    stop = "MAX_STEPS"
    mode = "scroll_position"
    last: dict[str, Any] | None = None
    while steps < max_steps:
        if clock() >= deadline:
            stop = "TIME_LIMIT"
            break
        result = _evaluate(page, CONTAINER_STEP_JS, {"key": key, "axis": axis, "pixels": pixels})
        if not isinstance(result, dict) or "position" not in result:
            stop = "CONTAINER_UNAVAILABLE"
            break
        steps += 1
        last = result
        if not result.get("moved"):
            if result.get("at_end"):
                stop = "END_OF_CONTAINER"
                break
            mode = "mouse_wheel"
            if not _wheel(page, result.get("center") or {}, axis, pixels):
                stop = "SCROLL_UNAVAILABLE"
                break
            if not settle():
                timed_out += 1
            position = _evaluate(page, CONTAINER_POSITION_JS, {"key": key, "axis": axis})
            if not isinstance(position, (int, float)) or position <= result.get("before", 0):
                stop = "CONTAINER_DID_NOT_MOVE"
                break
            last = {**result, "position": int(position)}
            moved_steps += 1
            continue
        moved_steps += 1
        if not settle():
            timed_out += 1
        logger.info("Widget %s scroll step %d on %s: position %s of %s (visible %s px, content %s px); "
                    "JAQL requests started so far: %d", label, steps, key, result.get("position"),
                    result.get("max"), result.get("client_size"), result.get("scroll_size"),
                    _activity(observer)["jaql_requests_started"])
    return {"axis": label, "container": key, "steps": steps, "steps_moved": moved_steps, "stop_reason": stop,
            "mode": mode, "quiet_waits_timed_out": timed_out,
            "final_position": last.get("position") if last else None,
            "max_position": last.get("max") if last else None,
            "visible_size": last.get("client_size") if last else None,
            "content_size": last.get("scroll_size") if last else None}


def explore_widget_scroll(page: Any, observer: Any, settings: ScrollSettings, widget_ids: Iterable[str],
                          title: str | None = None, sleep: Pump | None = None,
                          clock: Callable[[], float] = time.monotonic,
                          exclude_widget_ids: Iterable[str] = (),
                          exclude_titles: Iterable[str] = ()) -> dict[str, Any]:
    """Sweep the target widget's nested scroll containers, horizontally then vertically.

    Independent of whether the targets were already observed, so the report can say
    whether scrolling inside the widget triggers additional requests or only renders
    data already loaded. Changes scroll positions only; sends no request.
    """
    if not settings.widget_scroll_enabled:
        return {"performed": False, "reason": "DISABLED"}
    pump = sleep or page_pump(page)
    ids = [wid for wid in widget_ids if wid]

    def settle() -> bool:
        return wait_for_quiet(observer, settings.quiet_ms, settings.max_wait_per_step_ms, pump, clock,
                              min_wait_ms=settings.horizontal_min_wait_ms)

    started = clock()
    deadline = started + settings.widget_scroll_max_seconds
    scrolled_into_view = _scroll_to_widgets(page, ids, settings.max_wait_per_step_ms) if ids else []
    if scrolled_into_view:
        settle()
    inventory = _evaluate(page, SCROLL_INVENTORY_JS, {
        "widget_ids": ids, "title": title or "", "limit": 15,
        "exclude_ids": [wid for wid in exclude_widget_ids if wid],
        "exclude_titles": [text for text in exclude_titles if text]})
    if not isinstance(inventory, dict) or not isinstance(inventory.get("items"), list):
        return {"performed": False, "reason": "SCROLL_INVENTORY_UNAVAILABLE"}
    items = [item for item in inventory["items"] if isinstance(item, dict) and item.get("key")]
    summary_of = lambda item: {field: item.get(field) for field in CONTAINER_FIELDS}
    widget_items = [item for item in items if item.get("scope") == "widget"]
    result: dict[str, Any] = {
        "performed": False,
        "widget_found": bool(inventory.get("widget_found")),
        "widget_located_by": inventory.get("widget_located_by"),
        "candidates_rejected_as_excluded": inventory.get("candidates_rejected_as_excluded", 0),
        "page_scroll_containers": [summary_of(item) for item in items if item.get("scope") == "page"],
        "widget_scroll_containers": [summary_of(item) for item in widget_items],
        "sweeps": [],
    }
    if not result["widget_found"]:
        result["reason"] = "TARGET_WIDGET_ELEMENT_NOT_FOUND"
        return result

    limit = max(0, settings.max_widget_containers)
    horizontal = sorted((i for i in widget_items if i.get("x")), key=lambda i: -(i.get("scroll_width") or 0))[:limit]
    vertical = sorted((i for i in widget_items if i.get("y")), key=lambda i: -(i.get("scroll_height") or 0))[:limit]
    totals_before = _activity(observer)
    plan = [("x", item, settings.horizontal_step_pixels, settings.horizontal_max_steps) for item in horizontal]
    plan += [("y", item, settings.step_pixels, settings.nested_vertical_max_steps) for item in vertical]
    probe_by_id = result["widget_located_by"] == "widget_id"
    probe_args = {"widget_ids": ids, "exclude_ids": [wid for wid in exclude_widget_ids if wid]}
    if probe_by_id:
        result["pivot_dom_probe"] = {"before_widget_scroll": _evaluate(page, PIVOT_DOM_PROBE_JS, probe_args)}
    for position, (axis, item, pixels, max_steps) in enumerate(plan):
        if probe_by_id and axis == "y" and (position == 0 or plan[position - 1][0] == "x"):
            result["pivot_dom_probe"]["after_horizontal_scroll"] = _evaluate(page, PIVOT_DOM_PROBE_JS, probe_args)
        before, sweep_started = _activity(observer), clock()
        sweep = _sweep(page, observer, item["key"], axis, pixels, max_steps, settle, deadline, clock)
        sweep["requests_during_sweep"] = _delta(before, _activity(observer))
        sweep["effect"] = scroll_effect(sweep["requests_during_sweep"])
        sweep["seconds"] = round(clock() - sweep_started, 1)
        result["sweeps"].append(sweep)
        logger.info("Widget %s sweep of %s ended (%s) after %d step(s): %s", sweep["axis"], item["key"],
                    sweep["stop_reason"], sweep["steps"], sweep["effect"])
    if probe_by_id and "after_horizontal_scroll" not in result["pivot_dom_probe"]:
        result["pivot_dom_probe"]["after_horizontal_scroll"] = _evaluate(page, PIVOT_DOM_PROBE_JS, probe_args)
    result.update({
        "performed": bool(result["sweeps"]),
        "horizontal_scroll_effect": _combined_effect(result["sweeps"], "horizontal", bool(horizontal)),
        "nested_vertical_scroll_effect": _combined_effect(result["sweeps"], "vertical", bool(vertical)),
        "requests_during_widget_scroll": _delta(totals_before, _activity(observer)),
        "elapsed_seconds": round(clock() - started, 1),
    })
    return result


def interactive_observe(pump: Pump, observer: Any, timeout_seconds: int, prompt: str,
                        input_fn: Callable[[str], str] = input,
                        clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """Keep delivering browser events while the operator scrolls; ends on Enter or after the timeout.

    The terminal read runs on a helper thread that never touches Playwright; the
    main thread keeps pumping Playwright so network events are processed.
    """
    done = threading.Event()

    def read_enter() -> None:
        owned = False
        try:
            with exclusive_stdin("the interactive Enter prompt", wait_seconds=STDIN_HANDOFF_SECONDS):
                owned = True
                try:
                    input_fn(prompt)
                except (EOFError, OSError, RuntimeError):
                    pass
        except StdinBusy:
            logger.warning("Terminal input is in use; the interactive window ends at its time limit instead of Enter")
        finally:
            if owned:
                done.set()

    threading.Thread(target=read_enter, name="ede-interactive-enter", daemon=True).start()
    start = clock()
    before = len(observer.jaql_requests())
    while not done.is_set() and clock() - start < timeout_seconds:
        pump(INTERACTIVE_POLL_SECONDS)
    ended_by = "ENTER" if done.is_set() else "TIMEOUT"
    if ended_by == "TIMEOUT":
        logger.warning("Interactive observation window reached its %d sec limit", timeout_seconds)
    return {"interactive_window_used": True, "ended_by": ended_by,
            "seconds": round(clock() - start, 1),
            "jaql_requests_during_window": len(observer.jaql_requests()) - before}
