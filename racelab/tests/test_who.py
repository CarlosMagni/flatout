"""One word says who drives each car (`state.who`), and one command changes it (`car.drive`): its Carrera controller, a
person's hand through a page, the computer, a program, or nobody. What must never happen: a car that starts by itself."""

from __future__ import annotations

import importlib
import json

from carreralib.connection import TimeoutError as CUTimeoutError

from racelab import app as app_mod
from racelab.api import server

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
            assert saved(tmp_path)[:3] == ["human", "bot", "human"]  # neither a hand's nor a program's car is kept as the computer's
            assert (await hold(client, 0, 6))["ok"] and await wait_until(lambda: app.sim.host_throttle(0) == 6)
            assert (await drive(client, 0, "hand"))["ok"] and app.bots.slots[0].manual == 6  # it has it already
            assert (await drive(client, 0, "computer"))["ok"] and app.bots.slots[0].output == 0  # waits for the session
            assert (await drive(client, 0, "carrera"))["ok"]
            assert await wait_until(lambda: app.sim.host_throttle(0) is None)
            assert await who() == ["carrera", "computer", "program", "carrera", "carrera", "carrera"]
            assert saved(tmp_path)[:3] == ["human", "bot", "human"]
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


def test_before_the_cu_answers_the_computer_s_cars_are_said_to_be_its_own(tmp_path):
    """The page said "Carrera controller" on the cars set to the computer, until the CU was there."""
    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            app.link_info.update(state="connecting", bots_supported=None)
            for d in app.cfg.drivers[1:4]:
                d.driven_by = "bot"
            app.cfg.drivers[3].enabled = False  # a car switched off has no computer either
            app.preferred_mode, app.mode = "advanced", "classic"  # as at the start: the mode follows once the CU has answered
            assert [app.who(s) for s in range(6)] == ["carrera", "computer", "computer", "carrera", "carrera", "carrera"]
            assert (await drive(client, 1, "carrera"))["ok"] and app.who(1) == "carrera" and saved(tmp_path)[1] == "human"
            app.link_info["bots_supported"] = False  # an old CU
            assert app.who(2) == "carrera"
            app.link_info["bots_supported"], app.preferred_mode = None, "classic"  # bots switched off by choice
            assert app.who(2) == "carrera"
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


def test_a_car_taken_by_hand_on_the_grid_is_not_filed_as_the_computer_s(tmp_path):
    """Its driver's laps were saved as the computer's and never reached the records."""
    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            for slot in (0, 1):
                assert (await drive(client, slot, "computer"))["ok"]
            assert (await op(client, "race.setup", settings={"type": "practice"}))["ok"]
            assert (await drive(client, 0, "hand", sure=True))["ok"]
            assert (await op(client, "race.start"))["ok"] and (await op(client, "race.stop"))["ok"]
            (path,) = (tmp_path / "sessions").glob("*.json")
            assert json.loads(path.read_text())["results"]["bot_slots"] == [1]
        finally:
            await stopped(app, client)

    run(main())


class Page:
    """A page (or a program, by its `agent` name) as the server sees it: a connection, with the name it was given."""

    def __init__(self, ws, name):
        self.ws, self.name, self.n = ws, name, 0

    @classmethod
    async def open(cls, client, agent=None):
        ws = await client.ws_connect(f"/ws?state_hz=1{f'&agent={agent}' if agent else ''}")
        return cls(ws, (await ws.receive_json())["client"])

    async def op(self, name, **args):
        self.n += 1
        await self.ws.send_json({"id": self.n, "op": name, **args})
        while (msg := await self.ws.receive_json()).get("id") != self.n:
            pass
        return msg


def test_a_program_takes_no_car_out_of_a_hand_and_leaves_none_to_the_computer(tmp_path):
    """The camera's roll call, or any script: `bot.claim` on the car a child drives was accepted, and `bot.unclaim` gave it
    to the computer, which drove off with it."""
    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            page, prog = await Page.open(client), await Page.open(client, "camera")
            assert (await page.op("car.drive", slot=0, who="hand"))["ok"]
            await op(client, "race.setup", settings={"type": "practice"})
            await op(client, "race.start")
            assert (await page.op("bot.throttle", slot=0, value=10, lane=False))["ok"]
            for name, args in (("bot.claim", {}), ("bot.claim", {"free": True}), ("bot.take", {"driver": "profile"}),
                               ("bot.take", {"driver": "api"}), ("bot.take", {"driver": "manual"})):
                r = await prog.op(name, slot=0, **args)
                assert (r["ok"], r.get("code")) == (False, "held"), (name, args, r)
            assert "slot" in (await prog.op("bot.claim", slot=9))["error"]
            await prog.op("bot.unclaim", slot=0)  # its clean-up, whatever became of the claim
            assert app.who(0) == "hand" and await wait_until(lambda: app.sim.host_throttle(0) == 10)
            # the hand gone, a program may have the car; it done, the car stands as before: not the computer's
            await page.op("car.drive", slot=0, who="nobody")
            assert (await prog.op("bot.claim", slot=0))["ok"] and app.who(0) == "program"
            await prog.op("bot.act", slot=0, throttle=6)
            assert await wait_until(lambda: app.sim.host_throttle(0) == 6) and saved(tmp_path)[0] == "human"
            await prog.op("bot.unclaim", slot=0)
            assert app.who(0) == "nobody" and app.bots.slots[0].agent is None
            assert await wait_until(lambda: app.sim.host_throttle(0) == 0, 0.3)
            assert not await wait_until(lambda: app.sim.host_throttle(0) != 0, 0.6)
            await op(client, "race.stop")
            # a car chosen for programs stays theirs between two of them, and is not saved as the computer's; the computer's,
            # lent to one, is the computer's again
            await op(client, "car.drive", slot=1, who="program")
            await op(client, "car.drive", slot=2, who="computer")
            for slot, after in ((1, "program"), (2, "computer")):
                assert (await prog.op("bot.claim", slot=slot, free=True))["ok"]
                await prog.op("bot.act", slot=slot, throttle=5)
                app._save()
                assert saved(tmp_path)[slot] == ("bot" if after == "computer" else "human")
                await prog.op("bot.unclaim", slot=slot)
                assert app.who(slot) == after and app.bots.slots[slot].output == 0, slot
        finally:
            await stopped(app, client)

    run(main())


def test_a_program_s_car_is_not_the_computer_s_after_a_restart_or_another_cu(tmp_path):
    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            await op(client, "car.drive", slot=4, who="program")
            assert saved(tmp_path)[4] == "human"
            await op(client, "cu.connect", transport="sim")
            assert await wait_until(lambda: app.link_info["state"] == "connected" and app.mode == "advanced")
            app._sync_driven_by()
            assert app.who(4) == "carrera"
        finally:
            await stopped(app, client)

    run(main())


def test_no_button_waits_for_the_link_to_be_back(tmp_path):
    """Two tries of the coding guide during a cut sent CODE twice in the same instant, seconds later, when the link was back:
    a car that drives by itself. And a race started during a cut ran its lights, and the computer's cars, 10 s later."""
    async def main():
        app, client = await started(make_config(tmp_path))
        pressed = []
        answer = None  # the CU's: None = it has it

        def press(button, done):
            pressed.append(button)
            done(b"T", answer)

        app.link.press = press
        try:
            app.link_info["state"] = "lost"
            for button in ("code", "code", "pace", "start"):
                r = await op(client, "cu.press", button=button)
                assert (r["ok"], r["code"]) == (False, "link")
            await op(client, "race.setup", settings={"type": "race", "laps": 3})
            assert (await op(client, "race.start"))["code"] == "link" and app.engine.state == "grid"
            assert pressed == []
            app.link_info["state"] = "connected"
            assert (await op(client, "cu.press", button="code"))["ok"] and len(pressed) == 1
            # the link is gone and nobody knows yet: said to have worked, an ESC that was lost let the guide send a second CODE
            answer = CUTimeoutError("nothing")
            r = await op(client, "cu.press", button="pace")
            assert (r["ok"], r["code"]) == (False, "no_answer")
        finally:
            await stopped(app, client)

    run(main())


def test_a_closed_page_gives_its_car_back_to_its_carrera_controller(tmp_path, monkeypatch):
    """The page closed after a game with a pad: the car's Carrera controller stayed dead, for the whole next race."""
    monkeypatch.setattr(app_mod, "PAGE_GONE_S", 0.6)
    monkeypatch.setattr(app_mod, "MANUAL_DEADMAN_S", 0.2)

    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            await op(client, "drivers.update", drivers=[{"slot": 0, "driven_by": "bot"}])  # it was the computer's once
            page = await Page.open(client)
            assert (await page.op("car.drive", slot=0, who="hand", sure=True))["ok"]
            await page.op("bot.throttle", slot=0, value=7, lane=False)
            await page.op("bot.throttle", slot=0, value=0, lane=False, hold=False)          # a closing page says so first
            assert app.who(0) == "nobody"
            assert not await wait_until(lambda: app.who(0) != "nobody", 0.9)                # behind another window: it waits
            await page.ws.close()
            assert not await wait_until(lambda: app.who(0) != "nobody", 0.3)                # being loaded again?
            assert await wait_until(lambda: app.who(0) == "carrera", 2) and saved(tmp_path)[0] == "human"
            assert await wait_until(lambda: app.sim.host_throttle(0) is None)
            # killed with the trigger squeezed: throttle 0 at once, then the same
            page = await Page.open(client)
            await page.op("car.drive", slot=0, who="hand")
            await page.op("bot.throttle", slot=0, value=9, lane=False)
            await page.ws.close()
            assert await wait_until(lambda: app.sim.host_throttle(0) == 0, 0.4) and app.who(0) == "nobody"
            assert await wait_until(lambda: app.who(0) == "carrera", 2)
            # lent to a program meanwhile: nobody's again, and no less its controller's
            await op(client, "car.drive", slot=0, who="hand")
            assert await wait_until(lambda: app.who(0) == "nobody", 2)
            for name in ("bot.claim", "bot.unclaim"):
                assert (await op(client, name, slot=0))["ok"]
            assert app.who(0) == "nobody" and await wait_until(lambda: app.who(0) == "carrera", 2)
        finally:
            await stopped(app, client)

    run(main())


def test_a_session_put_on_the_grid_does_not_wait_for_a_closed_page(tmp_path):
    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            gone, there = await Page.open(client), await Page.open(client)
            await gone.op("car.drive", slot=0, who="hand")
            await there.op("car.drive", slot=1, who="hand")
            await there.op("bot.throttle", slot=1, value=0, lane=False, hold=False)  # its window behind: it is still there
            await gone.ws.close()
            assert await wait_until(lambda: app.who(0) == "nobody")
            await op(client, "race.setup", settings={"type": "race", "laps": 3})
            assert [app.who(0), app.who(1)] == ["carrera", "nobody"]
        finally:
            await stopped(app, client)

    run(main())


def test_a_script_without_a_connection_holds_a_car_only_while_it_speaks(tmp_path, monkeypatch):
    """One `bot.throttle` over REST locked the car for every page: a REST client never disconnects."""
    monkeypatch.setattr(app_mod, "PAGE_GONE_S", 0.9)
    monkeypatch.setattr(app_mod, "MANUAL_DEADMAN_S", 0.3)

    async def main():
        app, client = await started(make_config(tmp_path))
        try:
            page = await Page.open(client)
            for value in (5, 0):
                assert (await drive(client, 0, "hand", by="script"))["ok"] and (await hold(client, 0, value, by="script"))["ok"]
                assert (await page.op("car.drive", slot=0, who="hand", sure=True))["code"] == "held"
                assert await wait_until(lambda: app.who(0) == "nobody", 0.6) and app.bots.slots[0].manual == 0
                assert (await page.op("car.drive", slot=0, who="hand"))["ok"]
                await page.op("car.drive", slot=0, who="carrera")
            await drive(client, 0, "hand", by="script")
            assert await wait_until(lambda: app.who(0) == "carrera", 2)               # nobody else took it
            await page.op("car.drive", slot=0, who="hand")
            assert not await wait_until(lambda: app.who(0) != "hand", 1.2)            # a page at rest keeps its car
        finally:
            await stopped(app, client)

    run(main())


def test_a_page_never_has_the_name_of_one_of_another_launch(tmp_path):
    """RaceLab restarted while a tablet slept: another page had its former name, and the car it asked for back was the one
    that page was racing."""
    async def name():
        app, client = await started(make_config(tmp_path))
        try:
            return (await Page.open(client)).name
        finally:
            await stopped(app, client)

    names = set()
    for _ in range(3):
        importlib.reload(server)  # as a new process: its count starts again
        names.add(run(name()))
    assert len(names) == 3 and all(n.startswith("ui-") for n in names), names
