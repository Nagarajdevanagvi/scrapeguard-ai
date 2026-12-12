"""Reuse the backend's fixtures so SDK tests run against the real app in-process."""

from backend.tests.conftest import client, sent_alerts  # noqa: F401  (pytest fixtures)
