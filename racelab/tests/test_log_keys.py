"""Every key a log entry gets, and every reason code a refusal carries, has its text in both UI languages
(web/js/i18n.js): "srv.<key>" for the log entries of app.py, hwtest.py and cu/firmware.py, "hw.why.<code>"
for the refusals of the hardware tests."""
import ast
import re
from pathlib import Path

import racelab

PKG = Path(racelab.__file__).parent


LOG_SOURCES = ("app.py", "hwtest.py", "cu/firmware.py")  # where `_log` is called


def i18n_keys(dictionary: str, prefix: str) -> set[str]:
    src = (PKG / "web/js/i18n.js").read_text()
    body = re.search(rf"^const {dictionary} = \{{(.*?)^\}};", src, re.S | re.M).group(1)
    return set(re.findall(rf'^\s*"({re.escape(prefix)}[^"]+)":', body, re.M))


def srv_keys(dictionary: str) -> set[str]:
    return i18n_keys(dictionary, "srv.")


def test_log_keys_translated():
    en, fr = srv_keys("en"), srv_keys("fr")
    assert en and en == fr, sorted(en ^ fr)
    for source in LOG_SOURCES:
        tree = ast.parse((PKG / source).read_text())
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "_log"]
        assert calls, source
        for call in calls:
            assert len(call.args) >= 3, f"{source} line {call.lineno}: _log without a key"
            for key, exact in heads(call.args[2]):
                ok = ("srv." + key in en) if exact else any(k.startswith("srv." + key) for k in en)
                assert ok, f"{source} line {call.lineno}: {key}"


def test_refusal_codes_translated():
    """"hw.why.<code>" for the hardware tests' page, "car.why.<code>" where a player reads it (who drives a car)."""
    codes = {"hw.why.": set(), "car.why.": set()}
    for source in ("app.py", "hwtest.py"):
        tree = ast.parse((PKG / source).read_text())
        for f in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
            family = codes["car.why." if f.name in ("_op_car_drive", "_check_drivable", "_bots_why", "_require_free") else "hw.why."]
            if f.name == "_bots_why":  # what it returns is a code, passed on by the others
                family |= {n.value for r in ast.walk(f) if isinstance(r, ast.Return) for n in ast.walk(r)
                           if isinstance(n, ast.Constant) and re.fullmatch("no_[a-z]+|old_cu|wait", str(n.value))}
            for n in ast.walk(f):
                if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "OpError" and len(n.args) >= 2:
                    if getattr(n.args[1], "id", "") == "why" and f.name == "_check_drivable":
                        continue  # _bots_why's
                    assert isinstance(n.args[1], ast.Constant), f"{source} line {n.lineno}: code not checkable"
                    family.add(n.args[1].value)
    assert codes["hw.why."] >= {"link", "bots", "session", "mode", "estop", "transport", "bots_active", "busy", "slot_api"}
    assert codes["car.why."] == {"session", "held", "sure", "slot_disabled", "no_such_car", "link", "no_cu", "no_iface", "old_cu", "wait"}
    for prefix, wanted in codes.items():
        en, fr = i18n_keys("en", prefix), i18n_keys("fr", prefix)
        assert en == fr, sorted(en ^ fr)
        assert {prefix + code for code in wanted} <= en, sorted(wanted)


def test_every_text_the_pages_ask_for_is_there_in_both_languages():
    keys = {name: i18n_keys(name, "") for name in ("en", "fr")}
    assert keys["en"] == keys["fr"], sorted(keys["en"] ^ keys["fr"])
    asked = {(f.name, key) for f in (PKG / "web/js").rglob("*.js") if f.name != "i18n.js"
             for key in re.findall(r'\bt\(\s*"([a-z][a-z0-9_.]+)"', f.read_text(encoding="utf-8"))}
    assert len(asked) > 500 and not {a for a in asked if a[1] not in keys["en"]}


def heads(node):
    """(key, exact) for a literal key, (prefix, False) for a built one ("cu_selected." + transport)."""
    if isinstance(node, ast.Constant):
        return [(node.value, True)]
    if isinstance(node, ast.IfExp):
        return heads(node.body) + heads(node.orelse)
    if isinstance(node, ast.BinOp):
        return [(k, False) for k, _ in heads(node.left)]
    if isinstance(node, ast.JoinedStr) and isinstance(node.values[0], ast.Constant):
        return [(node.values[0].value, False)]
    raise AssertionError(f"line {node.lineno}: key not checkable")
