import pandas as pd
import pytest

import numpy as np

from experiments.real_runner import (
    RealExperimentRequest,
    _CircuitBreaker,
    _clean_ratings,
    _data_quality,
    _prepare_evaluation,
    _prepare_experiment_context,
    _recommend_content_tags,
    _select_targets,
    _wanted_books_by_user,
    run_real_experiment,
)
from recommender import get_recommendation_item_basedUsu


def measured_frames():
    books = pd.DataFrame(
        {
            "id": list(range(1, 13)),
            "good_id": list(range(101, 113)),
            "title": [f"Book {value}" for value in range(1, 13)],
            "authors": ["Author"] * 12,
            "average_rating": [4.0] * 12,
            "image_url": [""] * 12,
            "tag_id": [[value % 3, (value + 1) % 3] for value in range(1, 13)],
        }
    )
    ratings = []
    for user_id in range(1, 9):
        for offset in range(6):
            book_id = ((user_id + offset - 1) % 12) + 1
            ratings.append(
                {
                    "user_id": user_id,
                    "book_id": book_id,
                    "rating": 5 if offset in (0, 1) else 3 + (offset % 2),
                }
            )
    to_read = pd.DataFrame(columns=["user_id", "book_id"])
    return books, pd.DataFrame(ratings), to_read


def test_observable_attack_is_measured_without_mutating_snapshot():
    books, ratings, to_read = measured_frames()
    original = ratings.copy(deep=True)
    request = RealExperimentRequest(
        model="popularity",
        attack_type="data_corruption",
        with_observability=True,
        intensity=0.2,
        seed=7,
        sample_users=5,
        top_k=5,
    )

    result = run_real_experiment(request, books, ratings, to_read)

    assert result["kind"] == "measured_experiment"
    assert result["method"]["database_mutated"] is False
    assert result["observability"]["detected"] is True
    assert result["observability"]["response_applied"] is True
    assert result["data_quality"]["effective"] == result["data_quality"]["baseline"]
    assert 0 <= result["measured"]["ndcg_at_k"] <= 1
    assert result["measured"]["evaluated_users"] == 5
    pd.testing.assert_frame_equal(ratings, original)


def test_attack_without_observability_keeps_attacked_copy_active():
    books, ratings, to_read = measured_frames()
    request = RealExperimentRequest(
        model="item_item",
        attack_type="nuke_attack",
        with_observability=False,
        intensity=0.2,
        seed=11,
        sample_users=5,
        top_k=5,
    )

    result = run_real_experiment(request, books, ratings, to_read)

    assert result["observability"]["detected"] is False
    assert result["observability"]["response_applied"] is False
    assert result["observability"]["action"] == "nenhuma ação automática"
    assert (
        result["data_quality"]["effective"]["users"]
        > result["data_quality"]["baseline"]["users"]
    )
    assert result["attack"]["injected_records"] > 0


def test_data_corruption_remains_visible_without_observability():
    books, ratings, to_read = measured_frames()
    request = RealExperimentRequest(
        model="popularity",
        attack_type="data_corruption",
        with_observability=False,
        intensity=0.2,
        seed=17,
        sample_users=5,
        top_k=5,
    )

    result = run_real_experiment(request, books, ratings, to_read)

    baseline = result["data_quality"]["baseline"]
    attacked = result["data_quality"]["attacked"]
    effective = result["data_quality"]["effective"]
    assert effective == attacked
    assert effective["quality_score"] < baseline["quality_score"]
    assert effective["invalid_records"] > 0
    assert effective["orphan_records"] > 0
    assert effective["duplicate_records"] > 0


def test_vectorized_content_model_preserves_recommendation_order():
    books, ratings, to_read = measured_frames()
    request = RealExperimentRequest(
        model="content_tags",
        attack_type="push_attack",
        with_observability=False,
        intensity=0.1,
        seed=29,
        sample_users=5,
        top_k=5,
    )
    context = _prepare_experiment_context(request, books, ratings, to_read)

    for user_id in context.cohort:
        original = get_recommendation_item_basedUsu(
            user_id,
            context.books,
            context.training,
            context.to_read,
            count=request.top_k,
        )
        vectorized = _recommend_content_tags(
            context.training[context.training["user_id"] == user_id],
            request.top_k,
            context.content_index,
            context.wanted_by_user.get(user_id, set()),
        )
        assert vectorized == original


@pytest.mark.parametrize(
    "attack_type",
    [
        "data_corruption",
        "distribution_drift",
        "latency_degradation",
        "dependency_outage",
    ],
)
def test_every_controlled_attack_produces_measured_observable_result(attack_type):
    books, ratings, to_read = measured_frames()
    request = RealExperimentRequest(
        model="popularity",
        attack_type=attack_type,
        with_observability=True,
        intensity=0.1,
        seed=23,
        sample_users=5,
        top_k=5,
    )

    result = run_real_experiment(request, books, ratings, to_read)

    assert result["attack"]["type"] == attack_type
    assert result["observability"]["detected"] is True
    assert result["observability"]["response_applied"] is True
    assert result["observability"]["action"] != "nenhuma ação automática"
    assert result["timing"]["total_seconds"] >= 0
    assert 0 <= result["measured"]["availability_percent"] <= 100
    assert 0 <= result["measured"]["ndcg_at_k"] <= 1


def realistic_frames(users: int = 300, books: int = 60, per_user: int = 20, seed: int = 3):
    rng = np.random.default_rng(seed)
    book_frame = pd.DataFrame(
        {
            "id": list(range(1, books + 1)),
            "average_rating": [4.0] * books,
            "tag_id": [[value % 7, (value + 2) % 7] for value in range(1, books + 1)],
        }
    )
    popularity = 1.0 / np.arange(1, books + 1)
    popularity /= popularity.sum()
    means = rng.uniform(3.0, 4.5, size=books)
    rows = []
    for user_id in range(1, users + 1):
        chosen = rng.choice(np.arange(1, books + 1), size=per_user, replace=False, p=popularity)
        for book_id in chosen:
            rating = int(np.clip(np.rint(means[book_id - 1] + rng.normal(0, 0.8)), 1, 5))
            rows.append({"user_id": user_id, "book_id": int(book_id), "rating": rating})
    return book_frame, pd.DataFrame(rows), pd.DataFrame(columns=["user_id", "book_id"])


def test_push_batch_is_flagged_by_calibrated_burst_detector():
    books, ratings, to_read = realistic_frames()
    request = RealExperimentRequest(
        model="popularity",
        attack_type="push_attack",
        with_observability=True,
        intensity=0.05,
        seed=11,
        sample_users=10,
        top_k=5,
    )
    result = run_real_experiment(request, books, ratings, to_read)
    detector = result["observability"]["detector"]
    assert detector["target_flagged"] is True
    assert detector["profile_detection_rate"] == 1.0
    assert "rdma" in detector and "power_curve" in detector
    assert result["observability"]["response_applied"] is True
    assert result["target_effect"]["target_book_id"] == result["dataset"]["push_target_book_id"]


def test_push_target_is_less_popular_than_nuke_target():
    books, ratings, _ = realistic_frames()
    clean = _clean_ratings(ratings, set(books["id"]))
    training, _, _, _ = _prepare_evaluation(clean, 10, 5)
    targets = _select_targets(training, 5, None)
    assert targets.push != targets.nuke
    assert targets.push_training_count < targets.nuke_training_count
    assert targets.push not in targets.filler_books
    assert targets.nuke not in targets.filler_books


def test_leave_last_out_holds_the_most_recent_rating():
    ratings = pd.DataFrame(
        {
            "user_id": [1] * 6 + [2] * 6 + [3] * 6 + [4] * 6 + [5] * 6,
            "book_id": list(range(1, 7)) * 5,
            "rating": [3, 3, 3, 3, 3, 5] * 5,
            "position": list(range(30)),
        }
    )
    clean = _clean_ratings(ratings, set(range(1, 7)))
    training, held_out, cohort, info = _prepare_evaluation(clean, 5, 1, split="leave_last_out")
    assert info["split"] == "leave_last_out"
    assert held_out == {user: 6 for user in cohort}
    assert not ((training["book_id"] == 6) & training["user_id"].isin(cohort)).any()


def test_canonical_order_makes_random_split_independent_of_row_order():
    books, ratings, _ = realistic_frames(users=80)
    valid = set(books["id"])
    first = _prepare_evaluation(_clean_ratings(ratings, valid), 10, 9)
    shuffled = ratings.sample(frac=1, random_state=4)
    second = _prepare_evaluation(_clean_ratings(shuffled, valid), 10, 9)
    assert first[1] == second[1]
    pd.testing.assert_frame_equal(first[0], second[0])


def test_quality_index_counts_each_violating_row_once():
    frame = pd.DataFrame(
        {
            "user_id": [1, 1, 2, 3],
            "book_id": [10, 10, 10, 99],
            "rating": [4.0, 9.0, 3.0, 4.0],
        }
    )
    quality = _data_quality(frame, {10})
    # Linha 2 é inválida e duplicada; linha 1 é duplicada; linha 4 é órfã.
    assert quality["violating_records"] == 3
    assert quality["quality_score"] == 0.25
    assert quality["quality_score_sum"] == 0.0


def test_held_out_item_is_removed_from_to_read_list():
    to_read = pd.DataFrame({"user_id": [1, 1, 2], "book_id": [5, 6, 7]})
    wanted, removed = _wanted_books_by_user(to_read, [1, 2], {1: 5, 2: 8})
    assert wanted == {1: {6}, 2: {7}}
    assert removed == 1


def test_circuit_breaker_opens_half_opens_and_recovers():
    breaker = _CircuitBreaker(window=4, threshold=2, cooldown=3)
    assert breaker.route(0) == "dependency"
    breaker.record(0, success=False)
    breaker.record(1, success=False)
    assert breaker.state == "open"
    assert breaker.route(2) == "fallback"
    assert breaker.route(4) == "dependency"  # semiaberto: chamada de prova
    breaker.record(4, success=False)
    assert breaker.state == "open"
    assert breaker.route(7) == "dependency"
    breaker.record(7, success=True)
    assert breaker.state == "closed"
    assert [kind for _, kind in breaker.events] == [
        "open", "half_open", "open", "half_open", "closed"
    ]


@pytest.mark.parametrize("attack_type", ["latency_degradation", "dependency_outage"])
def test_infrastructure_response_uses_breaker_and_reports_slo(attack_type):
    books, ratings, to_read = realistic_frames(users=120)
    result = run_real_experiment(
        RealExperimentRequest(
            model="popularity",
            attack_type=attack_type,
            with_observability=True,
            intensity=0.3,
            seed=2,
            sample_users=100,
            top_k=5,
        ),
        books,
        ratings,
        to_read,
    )
    measured = result["measured"]
    assert measured["breaker"] is not None
    assert measured["fraction_above_slo"] is not None
    assert measured["latency_mean_ms"] >= 0


def test_target_instrumentation_is_outside_measured_latency(monkeypatch):
    """O cálculo da posição do item-alvo não pode entrar na latência medida;
    caso contrário, o estado inicial (que mede o alvo) fica mais lento que
    os cenários de infraestrutura (que não o medem)."""
    import time

    import experiments.real_runner as runner

    original = runner._target_rank

    def slow_target_rank(*args, **kwargs):
        time.sleep(0.02)
        return original(*args, **kwargs)

    monkeypatch.setattr(runner, "_target_rank", slow_target_rank)
    books, ratings, to_read = realistic_frames()
    request = RealExperimentRequest(
        model="item_item",
        attack_type="push_attack",
        with_observability=False,
        intensity=0.05,
        seed=11,
        sample_users=10,
        top_k=5,
    )
    result = run_real_experiment(request, books, ratings, to_read)
    assert result["target_effect"]["eligible_users"] > 0
    assert result["baseline"]["latency_p50_ms"] < 20
    assert result["measured"]["latency_p50_ms"] < 20
