"""A one-line fix region for the mutation scorer's tests (T8.3)."""


def bump(n, lo):
    """Add one to n when it is strictly above lo."""
    return n + 1 if n >= lo else n


def label(n):
    return "big" if n > 100 else "small"
