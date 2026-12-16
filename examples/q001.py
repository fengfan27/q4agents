"""Q001 v1. Count preserved disagreements, not whether any proposition is true.

Run offline with Python 3. No network, agents, external packages or side effects.
+ means a supporting observation, - an opposing one. Positions are stable IDs.
"""
import itertools
import json


def reference(history):
    if all(value == "+" for value in history):
        return "support_only"
    if all(value == "-" for value in history):
        return "oppose_only"
    return "mixed"


def last_two(history):
    # Two bits: polarity of the penultimate and last observation.
    return {"++": "support_only", "--": "oppose_only"}.get(history[-2:], "mixed")


def presence_bits(history):
    # Two bits: at least one observation of each polarity has been seen.
    flags = 0
    for value in history:
        flags |= 1 if value == "+" else 2
    return flags


def count(n):
    rows = []
    for sequence in itertools.product("+-", repeat=n):
        history = "".join(sequence)
        answer = reference(history)
        baseline = last_two(history)
        flags = presence_bits(history)
        compact = {1: "support_only", 2: "oppose_only", 3: "mixed"}[flags]
        rows.append(dict(history=history, reference=answer, last_two=baseline,
                         presence_bits=format(flags, "02b"), decoded=compact))
    errors_a = [r for r in rows if r["reference"] != r["last_two"]]
    errors_b = [r for r in rows if r["reference"] != r["decoded"]]
    assert len(errors_a) == 2 ** (n - 1) - 2
    assert not errors_b
    assert all(r["reference"] == "mixed" for r in errors_a)
    return dict(n=n, total=len(rows), mixed=len(rows)-2,
                last_two_correct=len(rows)-len(errors_a),
                last_two_missed=len(errors_a),
                presence_correct=len(rows)-len(errors_b)), rows


def withdrawal():
    # Same pre-withdrawal bits and same first polarity, distinct correct updates.
    before = ["-+++", "--++"]
    assert [presence_bits(h) for h in before] == [3, 3]
    after = [reference(h[1:]) for h in before]
    assert after == ["support_only", "mixed"]
    return dict(before=before, flags=["11", "11"], remove_position=1,
                removed_polarity="-", expected_after=after)


if __name__ == "__main__":
    summary, cases = count(4)
    print(json.dumps(dict(experiment="q001-v1", primary=summary, cases=cases,
                          sensitivity=[count(n)[0] for n in range(2, 11)],
                          withdrawal_example=withdrawal()), indent=2))
