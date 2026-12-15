from tools.proof.generators import exercise, generate, inputs, self_check


def test_generated_inputs_use_app_shapes_and_harness_sides() -> None:
    cases = list(inputs(100))
    assert {kind for kind, _seed, _value in cases} == {
        "caption_stream",
        "settings",
        "learning_events",
    }
    for kind, _seed, value in cases:
        assert exercise(kind, value)
    self_check(100)


def test_generated_status_learning_events_carry_valid_deterministic_status() -> None:
    valid_statuses = {"new", "learning", "known", "ignored"}
    seen_statuses: set[str] = set()
    for kind, seed, value in inputs(300):
        if kind != "learning_events":
            continue
        assert generate(kind, seed) == value
        for event in value["events"]:
            if event["kind"] == "status":
                assert event.get("status") in valid_statuses
                seen_statuses.add(event["status"])
            else:
                assert "status" not in event
        assert exercise(kind, value)
    assert seen_statuses == valid_statuses
