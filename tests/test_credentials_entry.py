"""Scope credentials to the server so one installation can use different servers
independently."""

from polyglotic_desktop.main import SERVER, credentials_entry


def test_the_live_server_keeps_the_apps_own_entry() -> None:
    assert credentials_entry(SERVER, None) is None  # Polyglotic/device
    assert credentials_entry(SERVER + "/", None) is None


def test_any_other_server_has_an_entry_of_its_own() -> None:
    assert (
        credentials_entry("http://127.0.0.1:8217", None)
        == "Polyglotic/device@127.0.0.1:8217"
    )
    assert credentials_entry("http://127.0.0.1:8217", None) != credentials_entry(
        "http://127.0.0.1:8080", None
    )
    assert credentials_entry("https://staging.example", None) == (
        "Polyglotic/device@staging.example"
    )


def test_a_named_entry_wins() -> None:
    assert credentials_entry(SERVER, "Polyglotic/trial-288") == "Polyglotic/trial-288"
    assert credentials_entry("http://127.0.0.1:8217", "Polyglotic/x") == "Polyglotic/x"
