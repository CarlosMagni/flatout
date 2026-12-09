"""The headless bot-training tool: a short race on a saved layout, learning stored like the app's."""

from __future__ import annotations

from racelab.assembler import LayoutStore
from racelab.tools.train_bots import main


def test_a_short_headless_race_saves_what_the_bots_learned(tmp_path, capsys):
    curve = {"piece": "curve-r1-60", "turn": "left"}
    pieces = ([{"piece": "cu-connecting-section"}] + [{"piece": "straight"}] * 3 + [curve] * 3
              + [{"piece": "straight"}] * 4 + [curve] * 3)
    LayoutStore(tmp_path / "layouts").save("Test loop", pieces, None)
    assert main(["--data-dir", str(tmp_path), "--layout", "Test", "--preset", "maison", "--races", "1", "--laps", "3"]) == 0
    out = capsys.readouterr().out
    assert "race 1" in out and "best" in out and out.count("\n") >= 8        # a table row per bot
    learned = list((tmp_path / "bots" / "learned").glob("*.json"))
    assert learned and all("sim_test_loop" in f.name for f in learned)       # kept per layout "sim:<name>" and car
