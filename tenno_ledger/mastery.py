from dataclasses import dataclass
from math import isqrt

from tenno_ledger.models import CreditGate, MasteryKind, MasteryPolicy, RankUnlock

RULE_RANK_OUT_OF_RANGE = "rank_out_of_range"
RULE_NEGATIVE_FORMA_COUNT = "negative_forma_count"
RULE_GILDING_GATE = "gilding_gate"
RULE_FORMA_UNLOCK_CAP = "forma_unlock_cap"
RULE_UNCOUNTED_ITEM_CREDITED = "uncounted_item_credited"

# Reviewed: total affinity for rank N is this factor times N squared, keyed
# by the Mastery points the item awards per rank. Evidence is recorded in
# docs/data-contract.md, "Warframe profile import".
AFFINITY_PER_RANK_SQUARED = {100: 500, 200: 1000}


def maximum_mastery(policy: MasteryPolicy) -> int:
    """Total Mastery at maximum rank; zero for kind="none" items."""
    if policy.kind is MasteryKind.NONE:
        return 0
    return policy.max_rank * policy.points_per_rank


def earned_mastery(policy: MasteryPolicy, highest_credited_rank: int) -> int:
    """Mastery credited for the given rank; zero for kind="none" items."""
    if policy.kind is MasteryKind.NONE:
        return 0
    return highest_credited_rank * policy.points_per_rank


def remaining_mastery(policy: MasteryPolicy, highest_credited_rank: int) -> int:
    """Maximum minus earned.

    Assumes highest_credited_rank was validated within [0, max_rank];
    the result is negative for out-of-range input.
    """
    return maximum_mastery(policy) - earned_mastery(policy, highest_credited_rank)


def is_mastered(policy: MasteryPolicy, highest_credited_rank: int) -> bool | None:
    """True when the item reached its maximum rank.

    None when the item has no meaningful Mastery state (kind="none").
    """
    if policy.kind is MasteryKind.NONE:
        return None
    return highest_credited_rank == policy.max_rank


def credited_rank_from_affinity(policy: MasteryPolicy, affinity: int) -> int | None:
    """Highest credited rank for a profile's lifetime affinity on one item.

    The counter keeps growing after the item reaches its maximum rank, so
    the result is capped at max_rank. None when the item cannot earn
    Mastery or no reviewed affinity rule covers its policy.
    """
    if policy.kind is MasteryKind.NONE:
        return None
    factor = AFFINITY_PER_RANK_SQUARED.get(policy.points_per_rank)
    if factor is None:
        return None
    return min(policy.max_rank, isqrt(max(0, affinity) // factor))


def minimum_forma_count(policy: MasteryPolicy, highest_credited_rank: int) -> int:
    """Fewest Forma that make the credited rank reachable."""
    if policy.rank_unlock is not RankUnlock.FORMA_PLUS_TWO:
        return 0
    return max(0, (highest_credited_rank - 30 + 1) // 2)


@dataclass(frozen=True)
class ProgressViolation:
    rule: str
    message: str


def progress_violations(
    policy: MasteryPolicy,
    *,
    highest_credited_rank: int,
    gilded: bool,
    forma_count: int,
) -> tuple[ProgressViolation, ...]:
    violations: list[ProgressViolation] = []
    rank = highest_credited_rank
    if policy.kind is not MasteryKind.NONE and not (0 <= rank <= policy.max_rank):
        violations.append(
            ProgressViolation(
                RULE_RANK_OUT_OF_RANGE,
                f"highest_credited_rank {rank} outside [0, {policy.max_rank}]",
            )
        )
    if forma_count < 0:
        violations.append(
            ProgressViolation(
                RULE_NEGATIVE_FORMA_COUNT,
                f"forma_count {forma_count} is negative",
            )
        )
    if policy.credit_gate is CreditGate.GILDED and rank > 0 and not gilded:
        violations.append(
            ProgressViolation(
                RULE_GILDING_GATE,
                "positive credited rank requires gilded=True",
            )
        )
    if (
        policy.rank_unlock is RankUnlock.FORMA_PLUS_TWO
        and rank > 30
        and rank > min(policy.max_rank, 30 + 2 * forma_count)
    ):
        violations.append(
            ProgressViolation(
                RULE_FORMA_UNLOCK_CAP,
                f"credited rank {rank} exceeds forma unlock cap "
                f"min({policy.max_rank}, 30 + 2 x {forma_count})",
            )
        )
    if policy.kind is MasteryKind.NONE and rank > 0:
        violations.append(
            ProgressViolation(
                RULE_UNCOUNTED_ITEM_CREDITED,
                "uncounted item cannot contribute positive Mastery",
            )
        )
    return tuple(violations)
