import json

import pytest

from momukbot.core.local_intent import interpret
from momukbot.rank_local import nearby_reply


CONDITIONS = {
    "radius_m": 1000, "required_tags": [], "excluded_tags": ["국밥"],
    "preferred_tags": ["한식"], "supported": True,
}


def test_interpretation_filters_candidates_and_records_fixed_scores(tmp_path):
    candidates = tmp_path / "owned.json"
    candidates.write_text(json.dumps({"candidates": [
        {"id": "soup", "name": "Soup", "latitude": 37, "longitude": 127, "tags": ["국밥", "한식"]},
        {"id": "rice", "name": "Rice", "latitude": 37, "longitude": 127, "tags": ["한식"]},
    ]}), encoding="utf-8")
    audit = tmp_path / "audit.jsonl"
    request = "1km 안에서 국밥 빼고 한식"
    conditions = interpret(request, lambda _: json.dumps(CONDITIONS))
    reply = nearby_reply(37, 127, path=candidates, conditions=conditions, audit_path=audit)
    row = json.loads(audit.read_text(encoding="utf-8"))
    assert "Rice" in reply and "Soup" not in reply
    assert row["conditions"]["excluded_tags"] == ["국밥"]
    assert row["ranked"][0]["score_parts"]["request_fit"] == 40
    assert request not in audit.read_text(encoding="utf-8")
    assert "latitude" not in row and "longitude" not in row


@pytest.mark.parametrize("override", [
    {"radius_m": 10000}, {"weights": {}}, {"supported": False},
    {"required_tags": ["국밥"]}, {"preferred_tags": "한식"},
])
def test_invalid_or_unsupported_conditions_do_not_reach_ranking(override):
    with pytest.raises(ValueError):
        interpret("요청", lambda _: json.dumps(CONDITIONS | override))
