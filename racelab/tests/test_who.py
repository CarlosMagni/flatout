"""One word says who drives each car (`state.who`), and one command changes it (`car.drive`): its Carrera controller, a
person's hand through a page, the computer, a program, or nobody. What must never happen: a car that starts by itself."""

from __future__ import annotations

import json

from .test_api import make_config, op, run, started, stopped, wait_until


async def drive(client, slot, who, by="ui-1", **more):
    r = await client.post("/api/car.drive", json={"slot": slot, "who": who, **more}, headers={"X-Agent": by})
    return await r.json()


async def hold(client, slot, value, by="ui-1", **more):
    r = await client.post("/api/bot.throttle", json={"slot": slot, "value": value, "lane": False, **more}, headers={"X-Agent": by})
    return await r.json()


def saved(tmp_path):
    return [d["driven_by"] for d in json.loads((tmp_path / "settings.json").read_text())["drivers"][:6]]


def test_one_word_per_car_whoever_changes_it(tmp_path):
    async def main():
        app, client = await started(make_config(tmp_path))

        async def who():
            state = await (await client.get("/api/state")).json()
            return state["who"]

        try:
            assert await who() == ["carrera"] * 6
            taken = []  # every driver a slot is given: the computer must never have the car in between
            app.bots._on_event = lambda name, data: taken.append((data["slot"], data["driver"])) if name == "bot" else None
            assert (await drive(client, 0, "hand"))["result"]["who"] == "hand"
            assert taken == [(0, "manual")]
            assert (await drive(client, 1, "computer"))["ok"] and (await drive(client, 2, "program"))["ok"]
            assert await who() == ["hand", "computer", "program", "carrera", "carrera", "carrera"]
            state = await (await client.get("/api/state")).json()
            assert state["bots"][0]["manual_by"] == "ui-1" and state["bots"][0]["manual_cut"] is False
            assert saved(tmp_path)[:3] == ["human", "bot", "bot"]  # a hand's car is never kept as the computer's
            assert (await hold(client, 0, 6))["ok"] and await wait_until(lambda: app.sim.host_throttle(0) == 6)
            assert (await drive(client, 0, "hand"))["ok"] and app.bots.slots[0].manual == 6  # it has it already
            assert (await drive(client, 0, "computer"))["ok"] and app.bots.slots[0].output == 0  # waits for the session
            assert (await drive(client, 0, "carrera"))["ok"]
            assert await wait_until(lambda: app.sim.host_throttle(0) is None)
            assert await who() == ["carrera", "computer", "program", "carrera", "carrera", "carrera"]
            assert saved(tmp_path)[:3] == ["human", "bot", "bot"]
            # the former commands say the same word
            await op(client, "drivers.update", drivers=[{"slot": 3, "driven_by": "bot"}, {"slot": 1, "driven_by": "human"}])
            await op(client, "bot.take", slot=3, driver="manual")
            assert await who() == ["carrera", "carrera", "program", "nobody", "carrera", "carrera"]
            await op(client, "bot.throttle", slot=3, value=4)
            await op(client, "bot.claim", slot=2, free=True)
            assert (await who())[2:4] == ["program", "hand"]
            await op(client, "bot.release", slot=3)
            await op(client, "mode.set", mode="classic")
            assert await who() == ["carrera"] * 6
        finally:
            await stopped(app, client)

    run(main())


def test_the_first_hand_switches_driving_on_and_starts_nobody_elses_car(tmp_path):
    """With the bots off, a car once given to the computer is on its Carrera controller: a child's pad on car 1 must not
    make car 3 drive by itself."""
    async def main():
        cfg = make_config(tmp_path, mode="classic")
        cfg.drivers[2].driven_by = cfg.drivers[4].driven_by = "bot"
        app, client = await started(cfg)
        try:
            assert (await drive(client, 0, "carrera"))["ok"] and app.mode == "classic"
            assert (await drive(client, 0, "hand"))["ok"]
            state = await (await client.get("/api/state")).json()
            assert state["mode"] == "advanced" and state["who"] == ["hand"] + ["carrera"] * 5
            assert saved(tmp_path) == ["human"] * 6
            app._sync_driven_by()
            assert [s.driver for s in app.bots.slots[:6]] == ["manual"] + [None] * 5
        finally:
            await stopped(app, client)

    run(main())


def test_what_is_refused_and_why(tmp_path):
    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            async def refused(slot, who, code, by="ui-1", **more):
                before = [(s.driver, s.manual_by, s.manual) for s in app.bots.slots], [d.driven_by for d in app.cfg.drivers]
                r = await drive(client, slot, who, by, **more)
                assert (r["ok"], r.get("code")) == (False, code), r
                assert before == ([(s.driver, s.manual_by, s.manual) for s in app.bots.slots], [d.driven_by for d in app.cfg.drivers])

            await refused(0, "robot", None)
            await refused(6, "hand", "no_such_car")
            # the computer's and a program's car: asked for
            for who in ("computer", "program"):
                await drive(client, 0, who)
                await refused(0, "hand", "sure")
                assert (await drive(client, 0, "hand", sure=True))["ok"]
            # another page's: never, whatever it says; but its Carrera controller can have it back
            await hold(client, 0, 7)
            for who in ("hand", "computer", "program", "nobody"):
                await refused(0, who, "held", by="ui-2", sure=True)
            assert (await hold(client, 0, 9, by="ui-2"))["ok"] is False and app.bots.slots[0].manual == 7
            assert (await drive(client, 0, "carrera", by="ui-2"))["ok"]
            assert (await hold(client, 0, 9))["ok"] is False                      # the one who had it is told
            # a session runs
            await drive(client, 0, "hand")
            await op(client, "drivers.update", drivers=[{"slot": 3, "enabled": False}])
            await op(client, "race.setup", settings={"type": "practice"})
            await op(client, "race.start")
            await refused(0, "carrera", "session")
            for who in ("hand", "computer", "program"):
                await refused(1, who, "session")
            await refused(3, "hand", "session")
            assert (await drive(client, 0, "computer"))["ok"]                     # between RaceLab's own drivers: yes
            await refused(0, "hand", "sure")
            assert (await drive(client, 0, "hand", sure=True))["ok"]
        finally:
            await stopped(app, client)

    run(main())


def test_a_switched_off_car_is_switched_on_by_the_hand_that_takes_it(tmp_path):
    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            await op(client, "drivers.update", drivers=[{"slot": 3, "enabled": False}])
            assert (await drive(client, 3, "hand"))["ok"] and app.cfg.drivers[3].enabled
            state = await (await client.get("/api/state")).json()
            assert [c["enabled"] for c in state["cars"] if c["slot"] == 3] == [True]
        finally:
            await stopped(app, client)

    run(main())


def test_a_cu_that_cannot_says_so(tmp_path):
    async def main():
        cfg = make_config(tmp_path, bot_firmware=False)
        cfg.sim.firmware = "337"
        app, client = await started(cfg)
        try:
            r = await drive(client, 0, "hand")
            assert r["ok"] is False and r["code"] == "old_cu"
            assert (await drive(client, 0, "carrera"))["ok"]
            await op(client, "cu.connect", transport="none")
            assert (await drive(client, 0, "hand"))["code"] == "no_cu"
        finally:
            await stopped(app, client)

    run(main())


def test_a_player_who_leaves_gives_the_car_back_never_to_the_computer(tmp_path):
    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            await op(client, "drivers.update", drivers=[{"slot": 0, "driven_by": "bot"}])  # it was the computer's
            assert (await drive(client, 0, "hand", sure=True))["ok"]
            await hold(client, 0, 8)
            assert (await drive(client, 0, "nobody"))["ok"]
            assert app.who(0) == "carrera" and app.cfg.drivers[0].driven_by == "human"
            assert (await drive(client, 1, "nobody"))["ok"] and app.who(1) == "carrera"    # nothing to leave
            # during a session: it stands, anybody may take it, and goes back at the end
            await drive(client, 0, "hand")
            await drive(client, 1, "hand", by="ui-2")
            await drive(client, 2, "computer")
            await op(client, "race.setup", settings={"type": "practice"})
            await op(client, "race.start")
            assert await wait_until(lambda: app.engine.state == "running")
            await hold(client, 0, 8)
            assert await wait_until(lambda: app.sim.host_throttle(0) == 8)
            assert (await drive(client, 0, "nobody"))["ok"]
            assert app.who(0) == "nobody" and await wait_until(lambda: app.sim.host_throttle(0) == 0)
            assert (await drive(client, 0, "hand", by="ui-2"))["ok"] and app.who(0) == "hand"
            assert (await drive(client, 0, "nobody", by="ui-2"))["ok"]
            await op(client, "race.stop")
            assert await wait_until(lambda: app.engine.state in ("idle", "finished"))
            assert [app.who(s) for s in range(3)] == ["carrera", "hand", "computer"]
            assert saved(tmp_path)[:3] == ["human", "human", "bot"]
        finally:
            await stopped(app, client)

    run(main())


def test_a_page_that_goes_and_comes_back(tmp_path):
    """Its window no longer in front, it lets the car go to the window that is; its connection broken, it finds it again
    under its new name though the server still believes in the former one."""
    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            await drive(client, 0, "hand")
            await hold(client, 0, 0, hold=False)
            assert app.who(0) == "nobody"
            assert (await drive(client, 0, "hand", by="ui-2"))["ok"]              # the big screen's window, now in front
            assert (await hold(client, 0, 5))["ok"] is False
            await hold(client, 0, 0, by="ui-2", hold=False)
            assert (await hold(client, 0, 5))["ok"] and app.who(0) == "hand"      # nobody took it: simply going on
            assert (await drive(client, 0, "hand", by="ui-9"))["code"] == "held"
            assert (await drive(client, 0, "hand", by="ui-9", was="ui-1"))["ok"]
            assert app.bots.slots[0].manual_by == "ui-9" and app.bots.slots[0].manual == 0
            app.client_gone("ui-1")                                               # the old connection dies at last
            assert app.who(0) == "hand"
            app.client_gone("ui-9")
            assert app.who(0) == "nobody"
        finally:
            await stopped(app, client)

    run(main())


def test_car_7_has_no_carrera_controller(tmp_path):
    async def main():
        cfg = make_config(tmp_path)
        cfg.sim.firmware = "8401"
        app, client = await started(cfg)
        try:
            state = await (await client.get("/api/state")).json()
            assert state["who"] == ["carrera"] * 6 + ["nobody"]
            assert (await drive(client, 6, "hand"))["ok"] and app.who(6) == "hand" and app.cfg.drivers[6].enabled
            # another CU in its place, then this one again: not the computer's
            for n in (6, 7):
                app.link_info["bot_slots"] = n
                app._bots_link_changed()
            assert app.who(6) == "nobody" and app.bots.slots[6].driver is None
            assert (await drive(client, 6, "computer"))["ok"] and (await drive(client, 6, "carrera"))["ok"]
            assert app.who(6) == "nobody"
        finally:
            await stopped(app, client)

    run(main())
