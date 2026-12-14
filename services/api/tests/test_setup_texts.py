"""CL-346: what `crewhub setup` says. In memory: no program is started, nothing is written."""

from test_start_proof import load_crewhub


def test_an_untrusted_folder_gets_the_exact_steps_and_the_home_folder_is_never_the_one_to_trust(
    tmp_path, monkeypatch
) -> None:
    cli = load_crewhub()
    home = tmp_path / "home"
    work = home / "My Projects"
    work.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    at_home = cli.untrusted_folder_text("claude", str(home))
    assert "your home folder" in at_home and "do not trust that" in at_home
    assert "mkdir -p ~/crewhub-assistant && cd ~/crewhub-assistant" in at_home
    assert (
        "start claude there, choose Yes (the first choice)" in at_home
        and "run this again from that folder:\n         crewhub setup" in at_home
    )
    elsewhere = cli.untrusted_folder_text(
        "claude", str(work)
    )  # another folder: its own steps, quoted
    assert (
        f"cd '{work}'" in elsewhere
        and "home folder" not in elsewhere
        and "crewhub-assistant" not in elsewhere
    )


def test_in_the_app_the_closing_text_is_go_back_to_the_app_and_a_checkout_keeps_its_text(
    tmp_path, monkeypatch
) -> None:
    cli = load_crewhub()
    monkeypatch.delenv("CREWHUB_LOOPBACK_PORT", raising=False)
    monkeypatch.delenv("CREWHUB_SECRETS_DIR", raising=False)
    monkeypatch.setenv("CHL_APP_DATA", str(tmp_path))
    app = cli.setup_closing_block()
    assert "Go back to the Crewhub app." in app
    for gone in ("8091", "password", "watcher", "web", "NEXT STEP"):
        assert gone not in app
    monkeypatch.delenv("CHL_APP_DATA")
    assert "NEXT STEP 2 of 2: open the web and sign in." in cli.setup_closing_block()
