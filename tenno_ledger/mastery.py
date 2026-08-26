from dataclasses import dataclass

from tenno_ledger.models import CreditGate, MasteryKind, MasteryPolicy, RankUnlock

RULE_RANK_OUT_OF_RANGE = "rank_out_of_range"
RULE_NEGATIVE_FORMA_COUNT = "negative_forma_count"
RULE_GILDING_GATE = "gilding_gate"
RULE_FORMA_UNLOCK_CAP = "forma_unlock_cap"
RULE_UNCOUNTED_ITEM_CREDITED = "uncounted_item_credited"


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
