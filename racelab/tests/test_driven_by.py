"""One setting per slot, `driven_by` ("human" | "bot"): saved with the drivers, locked during a session,
always human in classic mode, and the only way to give a car to the computer."""

from __future__ import annotations

import json

import pytest

from racelab.config import Config, ConfigError, _merge, load_config

from .test_api import make_config, op, run, started, stopped, wait_until


def bot(*slots):
    return [{"slot": s, "driven_by": "bot"} for s in slots]


def test_bot_slot_is_taken_on_the_virtual_cu_and_bot_ops_need_it(tmp_path):
    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            # a human slot cannot be taken: take, claim, with a reason code
            for name, args in (("bot.take", {"slot": 0, "driver": "manual"}), ("bot.claim", {"slot": 0})):
                r = await op(client, name, **args)
                assert r["ok"] is False and r["code"] == "slot_human" and r["params"] == {"car": 1}
            assert app.bots.slots[0].driver is None
            # setting it to bot takes it, with its saved profile
            assert (await op(client, "drivers.update", drivers=bot(0)))["ok"]
            assert app.bots.slots[0].driver == "profile"
            assert await wait_until(lambda: app.sim.host_throttle(0) is not None)
            state = await (await client.get("/api/state")).json()
            assert state["driven_by"][:3] == ["bot", "human", "human"]
            # the kinds of control are picked among the bot slots
            assert (await op(client, "bot.take", slot=0, driver="manual"))["ok"]
            await op(client, "bot.throttle", slot=0, value=5)
            assert await wait_until(lambda: app.sim.host_throttle(0) == 5)
            assert (await op(client, "bot.take", slot=1, driver="manual"))["ok"] is False
            # an agent giving up its claim leaves the slot as it was before
            for before in ("manual", "profile"):
                await op(client, "bot.take", slot=0, driver=before)
                await op(client, "bot.claim", slot=0, free=True)
                assert app.bots.slots[0].driver == "api"
                await op(client, "bot.unclaim", slot=0)
                assert app.bots.slots[0].driver == before
            # human again: released, the controller is back
            assert (await op(client, "drivers.update", drivers=[{"slot": 0, "driven_by": "human"}]))["ok"]
            assert app.bots.slots[0].driver is None
            assert await wait_until(lambda: app.sim.host_throttle(0) is None)
            # bot.release is the same setting
            await op(client, "drivers.update", drivers=bot(0))
            assert (await op(client, "bot.release", slot=0))["ok"]
            assert app.cfg.drivers[0].driven_by == "human" and app.bots.slots[0].driver is None
        finally:
            await stopped(app, client)

    run(main())


def test_driven_by_is_validated_and_locked_during_a_session(tmp_path):
    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            for bad in ({"slot": 0, "driven_by": "robot"}, {"slot": 6, "driven_by": "bot"}):
                r = await op(client, "drivers.update", drivers=[bad])
                assert r["ok"] is False and "driven_by" in r["error"]
            assert app.cfg.drivers[0].driven_by == "human"
            await op(client, "drivers.update", drivers=bot(1))
            await op(client, "race.setup", settings={"type": "practice"})
            await op(client, "race.start")
            r = await op(client, "drivers.update", drivers=bot(2))
            assert r["ok"] is False and r["code"] == "session"
            r = await op(client, "bot.release", slot=1)  # releasing is the same setting: locked too
            assert r["ok"] is False and r["code"] == "session"
            assert app.cfg.drivers[1].driven_by == "bot" and app.cfg.drivers[2].driven_by == "human"
            assert app.bots.slots[1].driver == "profile"
        finally:
            await stopped(app, client)

    run(main())


def test_classic_mode_forces_human_but_keeps_the_saved_choice(tmp_path):
    async def main():
        app, client = await started(make_config(tmp_path, mode="classic"))
        try:
            assert (await op(client, "drivers.update", drivers=bot(0)))["ok"]  # saved, dormant
            state = await (await client.get("/api/state")).json()
            assert state["mode"] == "classic" and set(state["driven_by"]) == {"human"}
            assert app.bots.slots[0].driver is None
            r = await op(client, "bot.take", slot=0, driver="manual")
            assert r["ok"] is False and "advanced" in r["error"]
            # advanced mode: the saved choice is in effect, the slot is taken
            assert (await op(client, "mode.set", mode="advanced"))["ok"]
            assert app.driven_by(0) == "bot" and app.bots.slots[0].driver == "profile"
            # and back to classic: handed back, the choice is kept
            await op(client, "mode.set", mode="classic")
            assert app.bots.slots[0].driver is None and app.cfg.drivers[0].driven_by == "bot"
            assert app.driven_by(0) == "human"
        finally:
            await stopped(app, client)

    run(main())


def test_a_disabled_driver_is_not_given_to_a_bot(tmp_path):
    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            await op(client, "drivers.update", drivers=[{"slot": 3, "driven_by": "bot", "enabled": False}])
            assert app.bots.slots[3].driver is None
            await op(client, "drivers.update", drivers=[{"slot": 3, "enabled": True}])
            assert app.bots.slots[3].driver == "profile"
        finally:
            await stopped(app, client)

    run(main())


def test_driven_by_survives_a_restart(tmp_path):
    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            await op(client, "drivers.update", drivers=bot(2, 4))
        finally:
            await stopped(app, client)
        saved = json.loads((tmp_path / "settings.json").read_text())
        assert [d["driven_by"] for d in saved["drivers"][:6]] == ["human", "human", "bot", "human", "bot", "human"]
        cfg = make_config(tmp_path)
        cfg.drivers = load_config(None, data_dir=str(tmp_path)).drivers
        app, client = await started(cfg)
        try:
            assert await wait_until(lambda: app.bots.slots[2].driver == "profile" and app.bots.slots[4].driver == "profile")
            assert app.bots.slots[0].driver is None
        finally:
            await stopped(app, client)

    run(main())


def test_a_car_driven_by_hand_is_never_left_to_the_computer(tmp_path):
    """A pad's car is a "bot" slot on the manual driver. Restarted, or with the bots off and on again, the slot would come
    back with its saved profile: a car that drives by itself at the next start. It is its controller's instead."""
    async def main():
        app, client = await started(make_config(tmp_path))
        saved = lambda: [d["driven_by"] for d in json.loads((tmp_path / "settings.json").read_text())["drivers"][:3]]  # noqa: E731
        try:
            await op(client, "drivers.update", drivers=bot(0, 1))
            assert saved() == ["bot", "bot", "human"]
            assert (await op(client, "bot.take", slot=0, driver="manual"))["ok"]
            assert saved() == ["human", "bot", "human"]
            state = await (await client.get("/api/state")).json()
            assert state["driven_by"][:2] == ["bot", "bot"]                                    # in effect
            assert [c["controller"] for c in state["cars"][:3]] == ["human", "bot", "human"]   # no BOT tag for a person
            await op(client, "bot.take", slot=0, driver="profile")
            assert saved() == ["bot", "bot", "human"]
            await op(client, "bot.take", slot=0, driver="manual")
            await op(client, "mode.set", mode="classic")
            await op(client, "mode.set", mode="advanced")
            assert await wait_until(lambda: app.bots.slots[1].driver == "profile")
            assert app.bots.slots[0].driver is None and app.driven_by(0) == "human"
            assert saved() == ["human", "bot", "human"]
        finally:
            await stopped(app, client)

    run(main())


def test_nor_when_the_cars_are_handed_back_for_another_cu_or_a_flash(tmp_path):
    async def main():
        cfg = make_config(tmp_path)
        cfg.sim.firmware = "8401"  # car 7 too
        app, client = await started(cfg)
        cars = [{"slot": s, "driven_by": "bot", "enabled": True} for s in (0, 1, 6)]
        try:
            for back in ("cu.connect", "flash"):
                await op(client, "drivers.update", drivers=cars)
                for slot in (0, 6):
                    assert (await op(client, "bot.take", slot=slot, driver="manual"))["ok"]
                if back == "flash":
                    app.link.firmware_update = lambda lines, recovery: None  # the CU is let go first, then nothing
                    app._flash_cu([], False)
                    app._sync_driven_by()
                else:
                    assert (await op(client, back, transport="sim"))["ok"]
                assert await wait_until(lambda: app.link_info["state"] == "connected" and app.mode == "advanced"
                                        and app.bots.slots[1].driver == "profile"), back
                assert [app.bots.slots[s].driver for s in (0, 6)] == [None, None], back
                assert [app.driven_by(s) for s in (0, 1, 6)] == ["human", "bot", "human"], back
                app._save()
                saved = json.loads((tmp_path / "settings.json").read_text())["drivers"]
                assert [saved[s]["driven_by"] for s in (0, 1)] == ["human", "bot"], back
        finally:
            await stopped(app, client)

    run(main())


def test_a_bad_saved_value_is_refused():
    for bad in ({"slot": 0, "driven_by": "robot"}, {"slot": 6, "driven_by": "bot"}):
        with pytest.raises(ConfigError, match="driven_by"):
            _merge(Config(), {"drivers": [bad]})
