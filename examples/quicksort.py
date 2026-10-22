"""A small standalone target for TestSprig's future end-to-end workflow."""


def quicksort(values: list[int]) -> list[int]:
    """Return a sorted copy of integers, including duplicates and negatives."""

    if len(values) < 2:
        return values.copy()

    pivot = values[0]
    smaller = [value for value in values[1:] if value < pivot]
    equal = [value for value in values[1:] if value == pivot]
    larger = [value for value in values[1:] if value > pivot]
    return quicksort(smaller) + [pivot, *equal] + quicksort(larger)
