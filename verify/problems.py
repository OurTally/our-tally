"""What was found, and how it is told. Part of verify.py."""

import sys

problems = []


def clear():
    """Take the progress line away before something is printed."""
    if sys.stdout.isatty():
        print(f"\r{'':78}\r", end="")


class CannotCheck(Exception):
    """The address or folder could not be read at all."""


def ok(text):
    clear()
    print(f"  OK       {text}")


def problem(text):
    problems.append(text)
    if len(problems) <= 50:
        clear()
        print(f"  PROBLEM  {text}")


def show(n):
    return "no number" if n is None else str(n)
