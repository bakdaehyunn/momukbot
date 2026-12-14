from datetime import date

from momukbot.core.local_ranker import Candidate, Evidence, rank
from momukbot.rank_local import explain_rows


TODAY = date(2026, 12, 14)


def test_score_breakdown_and_hard_filters():
    meal = Candidate("a", "A", 37, 127, ("lunch", "noodles"),
                     (Evidence("source", 1, TODAY, "ref-a"),), 0.8, 3)
    far = Candidate("b", "B", 37.1, 127, ("lunch", "noodles"))
    wrong = Candidate("c", "C", 37, 127, ("snack",))
    result = rank([meal, far, wrong], latitude=37, longitude=127, radius_m=800, as_of=TODAY,
                  required_tags=("lunch",), preferred_tags=("noodles",))
    assert [row["id"] for row in result] == ["a"]
    assert result[0]["score"] == 80.5
    assert result[0]["score_parts"]["repetition_penalty"] == -10
    assert result[0]["evidence_refs"] == ["ref-a"]
    requested = rank([meal], latitude=37, longitude=127, radius_m=800, as_of=TODAY,
                     preferred_tags=("noodles",), requested_place_id="a")
    assert requested[0]["score"] == 90.5


def test_repeated_source_does_not_inflate_score_and_missing_signals_are_neutral():
    evidence = Evidence("same-source", 1, TODAY)
    candidates = [
        Candidate("a", "A", 37, 127, evidence=(evidence,) * 10),
        Candidate("b", "B", 37, 127, evidence=(evidence,)),
        Candidate("c", "C", 37, 127),
    ]
    rows = rank(candidates, latitude=37, longitude=127, radius_m=800, as_of=TODAY)
    assert rows[0]["score"] == rows[1]["score"]
    assert rows[2]["evidence_status"] == "unverified"
    assert rows[2]["score_parts"]["personal_preference"] == 5


def test_explanations_only_render_known_positive_factors():
    rows = rank([Candidate("a", "A", 37, 127)], latitude=37, longitude=127,
                radius_m=800, as_of=TODAY)
    result = explain_rows(rows, lambda _: '{"a":"distance_fit","unknown":"request_fit"}')
    assert result == {"a": "추천 근거: 현재 위치와의 거리 (25점)"}
    assert explain_rows(rows, lambda _: '{"a":"evidence_quality"}') == {}
    assert explain_rows(rows, lambda _: "arbitrary prose") == {}
