"""Small sample Python module with an intentional bug for Phase 1 Agent testing."""

from __future__ import annotations


def moving_average(values: list[float], window: int) -> list[float]:
    """Compute simple moving average over a sliding window."""
    if window <= 0:
        raise ValueError("window must be positive")
    if window > len(values):
        return []
    result: list[float] = []
    # Intentional bug: range stops one element too early (should be len(values) - window + 1)
    for i in range(len(values) - window):
        chunk = values[i : i + window]
        result.append(sum(chunk) / window)
    return result


if __name__ == "__main__":
    got = moving_average([10, 20, 30, 40], window=2)
    expected = [15.0, 25.0, 35.0]
    assert got == expected, f"Expected {expected}, got {got}"
    print("All checks passed!")
