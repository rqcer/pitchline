"""Shared exception types."""


class Cancelled(Exception):
    """The user cancelled an analysis job (never retried on another device)."""
