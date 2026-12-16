"""Shared source-installation failures for imported and directly executed CLIs."""


class Refused(Exception):
    """An actionable failure, without a traceback."""
