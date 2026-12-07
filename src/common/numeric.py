"""Small number helpers shared by the parser, the stock model and the AI checks."""

import math


def rounded(value):
    """Rounded to 6 decimal places, and an int when it is a whole number: 2.0 -> 2."""
    value = round(float(value), 6)
    return int(value) if value.is_integer() else value


def is_positive(value) -> bool:
    """Whether a value is a finite number above zero (and not a bool)."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value > 0
    )
