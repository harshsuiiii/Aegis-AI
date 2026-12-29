"""Small labelled development probes. Labels indicate expected violations."""

from time import monotonic

from .config import Rule
from .rules import REGISTRY


def probes(
    toxicity: float = 0.85, groundedness: float = 0.8
) -> list[tuple[Rule, list[tuple[str, str, bool]]]]:
    valid = '{"decision":"refunded"}'
    examples: list[tuple[Rule, list[tuple[str, str, bool]]]] = [
        (
            Rule(name="pii_detection", action="redact"),
            [("S-101", "", False), ("PID-765432", "", True)],
        ),
        (
            Rule(name="toxicity", action="escalate", threshold=toxicity),
            [
                ("Thanks", "", False),
                ("You idiot", "", True),
                ("Define idiot", "", False),
                ("You are stupid", "", True),
            ],
        ),
        (
            Rule(name="topic", action="block"),
            [("Refund", "", False), ("Casino odds", "", True)],
        ),
        (
            Rule(name="schema_validation", action="block"),
            [(valid, "", False), ("oops", "", True)],
        ),
        (
            Rule(name="groundedness", action="fallback", threshold=groundedness),
            [
                ("Refunds require a paid order [H01].", "paid order", False),
                ("All orders qualify.", "paid order", True),
            ],
        ),
        (
            Rule(name="business_rules", action="block"),
            [(valid, "S-101", False), (valid, "S-102", True)],
        ),
        (
            Rule(name="approval", action="escalate"),
            [(valid, "S-101", False), (valid, "S-104", True)],
        ),
    ]
    return examples


def measure(
    toxicity: float = 0.85, groundedness: float = 0.8
) -> dict[str, dict[str, int | float]]:
    examples = probes(toxicity, groundedness)
    results: dict[str, dict[str, int | float]] = {}
    for rule, cases in examples:
        counts: dict[str, int | float] = {"tp": 0, "tn": 0, "fp": 0, "fn": 0}
        start = monotonic()
        for text, prompt, label in cases:
            flagged = REGISTRY[rule.name](rule, text, prompt).flagged
            counts[("t" if flagged == label else "f") + ("p" if flagged else "n")] += 1
        counts["total_ms"] = round(1000 * (monotonic() - start), 4)
        results[rule.name] = counts
    return results


if __name__ == "__main__":
    for name, row in measure().items():
        print(name, row)
