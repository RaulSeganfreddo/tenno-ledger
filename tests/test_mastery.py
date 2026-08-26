from tenno_ledger.mastery import (
    RULE_FORMA_UNLOCK_CAP,
    RULE_GILDING_GATE,
    RULE_NEGATIVE_FORMA_COUNT,
    RULE_RANK_OUT_OF_RANGE,
    RULE_UNCOUNTED_ITEM_CREDITED,
    earned_mastery,
    is_mastered,
    maximum_mastery,
    progress_violations,
    remaining_mastery,
)
from tenno_ledger.models import CreditGate, MasteryKind, MasteryPolicy, RankUnlock


def weapon_policy(
    max_rank: int = 30,
    points_per_rank: int = 100,
    credit_gate: CreditGate = CreditGate.NONE,
    rank_unlock: RankUnlock = RankUnlock.FIXED,
) -> MasteryPolicy:
    return MasteryPolicy(
        kind=MasteryKind.PER_RANK,
        max_rank=max_rank,
        points_per_rank=points_per_rank,
        credit_gate=credit_gate,
        rank_unlock=rank_unlock,
    )


def none_policy() -> MasteryPolicy:
    return MasteryPolicy(
        kind=MasteryKind.NONE,
        max_rank=0,
        points_per_rank=0,
        credit_gate=CreditGate.NONE,
        rank_unlock=RankUnlock.FIXED,
    )


def test_standard_weapon_calculation() -> None:
    policy = weapon_policy()
    assert maximum_mastery(policy) == 3000
    assert earned_mastery(policy, 0) == 0
    assert earned_mastery(policy, 30) == 3000
    assert remaining_mastery(policy, 0) == 3000
    assert remaining_mastery(policy, 30) == 0
    assert is_mastered(policy, 30) is True
    assert is_mastered(policy, 29) is False


def test_warframe_200_points_per_rank() -> None:
    policy = weapon_policy(points_per_rank=200)
    assert maximum_mastery(policy) == 6000
    assert earned_mastery(policy, 30) == 6000


def test_rank40_weapon_partially_completed() -> None:
    policy = weapon_policy(max_rank=40, rank_unlock=RankUnlock.FORMA_PLUS_TWO)
    assert maximum_mastery(policy) == 4000
    assert earned_mastery(policy, 30) == 3000
    assert remaining_mastery(policy, 30) == 1000
    assert is_mastered(policy, 40) is True
    assert is_mastered(policy, 30) is False


def test_rank40_necramech() -> None:
    policy = weapon_policy(
        max_rank=40, points_per_rank=200, rank_unlock=RankUnlock.FORMA_PLUS_TWO
    )
    assert maximum_mastery(policy) == 8000


def test_insufficient_forma_fails() -> None:
    policy = weapon_policy(max_rank=40, rank_unlock=RankUnlock.FORMA_PLUS_TWO)
    violations = progress_violations(
        policy, highest_credited_rank=31, gilded=False, forma_count=0
    )
    assert {v.rule for v in violations} == {RULE_FORMA_UNLOCK_CAP}


def test_sufficient_forma_passes() -> None:
    policy = weapon_policy(max_rank=40, rank_unlock=RankUnlock.FORMA_PLUS_TWO)
    violations = progress_violations(
        policy, highest_credited_rank=33, gilded=False, forma_count=2
    )
    assert {v.rule for v in violations} == set()


def test_forma_cap_boundary() -> None:
    policy = weapon_policy(max_rank=40, rank_unlock=RankUnlock.FORMA_PLUS_TWO)
    assert progress_violations(
        policy, highest_credited_rank=35, gilded=False, forma_count=2
    )
    assert progress_violations(
        policy, highest_credited_rank=34, gilded=False, forma_count=2
    ) == ()


def test_gilding_gate_before_and_after() -> None:
    policy = weapon_policy(credit_gate=CreditGate.GILDED)
    assert progress_violations(policy, highest_credited_rank=5, gilded=False, forma_count=0)
    assert progress_violations(policy, highest_credited_rank=5, gilded=True, forma_count=0) == ()
    assert progress_violations(policy, highest_credited_rank=0, gilded=False, forma_count=0) == ()


def test_ignored_item_none_policy() -> None:
    policy = none_policy()
    assert maximum_mastery(policy) == 0
    assert earned_mastery(policy, 0) == 0
    assert remaining_mastery(policy, 0) == 0
    assert is_mastered(policy, 0) is None
    assert progress_violations(policy, highest_credited_rank=0, gilded=False, forma_count=0) == ()
    violations = progress_violations(
        policy, highest_credited_rank=1, gilded=False, forma_count=0
    )
    assert {v.rule for v in violations} == {RULE_UNCOUNTED_ITEM_CREDITED}


def test_manual_correction_downward() -> None:
    policy = weapon_policy()
    assert earned_mastery(policy, 10) == 1000
    assert remaining_mastery(policy, 10) == 2000
    assert is_mastered(policy, 10) is False


def test_rank_out_of_range() -> None:
    policy = weapon_policy()
    assert progress_violations(policy, highest_credited_rank=31, gilded=False, forma_count=0)
    assert progress_violations(policy, highest_credited_rank=-1, gilded=False, forma_count=0)
    assert RULE_RANK_OUT_OF_RANGE in {
        v.rule
        for v in progress_violations(policy, highest_credited_rank=31, gilded=False, forma_count=0)
    }


def test_negative_forma_count() -> None:
    policy = weapon_policy()
    violations = progress_violations(
        policy, highest_credited_rank=0, gilded=False, forma_count=-1
    )
    assert {v.rule for v in violations} == {RULE_NEGATIVE_FORMA_COUNT}


def test_valid_progress_no_violations() -> None:
    policy = weapon_policy()
    assert progress_violations(
        policy, highest_credited_rank=15, gilded=False, forma_count=3
    ) == ()
