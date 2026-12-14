"""Guarded Pivot2 aggregate extraction (Phase 3A).

Nothing in this package contacts Sisense or sends WebSocket messages. It works
on messages the dashboard itself received, and it produces business values only
after the authorization gate in ``approval`` has been satisfied.
"""
