#!/usr/bin/env python3
"""Read a recording (run.py): rail words from the PD4 edges alone, serial, lamps, beeps.

    python3 decode.py v339/idle.jsonl              cycle table, word strings per position, timeline
    python3 decode.py v339/idle.jsonl --words      every word
    python3 decode.py v339/x.jsonl --at 3000       the cycle running at 3000 ms
    python3 decode.py --spec ...                   add the v339-physical.md §3.4 reading of each word
    python3 decode.py diff A.jsonl B.jsonl         words and serial bytes of two recordings
    python3 decode.py --selftest

The decoder assumes only a two-level line that idles high and carries Manchester-like bits:
- the bit period T and half bit come from the histogram of edge spacings;
- a word starts at a falling edge after >= 4 T of high (its "start" mid-bit edge); then an edge
  at a whole number of T from it is a mid-bit edge, one at a half number a boundary edge;
  bit = 1 for a falling mid-bit edge (high -> low), 0 for a rising one; the word ends at the first
  missing mid-bit edge;
- something that starts like a word and has no data bit is a dip (low for `width` us);
- edges that fit neither (the power-up word) are listed as unparsed.
Per word: t (start edge), n data bits, bits in wire order, end (last mid-bit edge + T/2),
period (start edge to next start edge), gap (end to next start edge), dips in that gap as
(offset from end, width).
"""
import json
import sys
from statistics import median


def load(path):
    lines = [json.loads(x) for x in open(path)]
    return lines[0], lines[1:]


def rail_edges(events):
    out = []
    for m in events:
        if "rail" in m:
            t, lv = m["t"], m["rail"]
            out.append((t, lv))
            for d in m["dt"]:
                t, lv = t + d, 1 - lv
                out.append((t, lv))
    return out


def bit_timing(edges):
    """(half bit, bit) in us from the edge spacings."""
    d = sorted(b[0] - a[0] for a, b in zip(edges, edges[1:]) if b[0] - a[0] < 500)
    short = [x for x in d if x < 1.5 * d[0]]
    h = median(short)
    return h, median(x for x in d if 1.5 * h <= x <= 2.5 * h)


def decode(edges):
    """(words, dips, unparsed) — see the module docstring."""
    half, T = bit_timing(edges)
    tol = T / 4
    words, dips, unparsed = [], [], []
    i, prev = 0, float("-inf")
    while i < len(edges):
        s0, lv = edges[i]
        if lv != 0 or s0 - prev < 4 * T:
            unparsed.append(edges[i])
            prev = s0
            i += 1
            continue
        bits, k, j, last = [], 1, i + 1, s0
        while j < len(edges):
            x = (edges[j][0] - s0) / T
            if abs(x - k) * T <= tol:                       # mid-bit edge of data bit k-1
                bits.append("1" if edges[j][1] == 0 else "0")
                last, k, j = edges[j][0], k + 1, j + 1
            elif abs(x - (k - 0.5)) * T <= tol:             # boundary edge
                j += 1
                if j == len(edges) or abs((edges[j][0] - s0) / T - k) * T > tol:
                    break                                   # back to idle: the word is over
            else:
                break
        if bits:
            words.append({"t": s0, "n": len(bits), "bits": "".join(bits), "end": last + T / 2, "dips": []})
        elif j > i + 1:
            dips.append((s0, edges[i + 1][0] - s0))
        else:
            unparsed.append(edges[i])
        prev = edges[j - 1][0]
        i = j
    for w, nxt in zip(words, words[1:]):
        w["period"] = nxt["t"] - w["t"]
        w["gap"] = nxt["t"] - w["end"]
    k = 0
    for t, width in dips:
        while k + 1 < len(words) and words[k + 1]["t"] < t:
            k += 1
        if words and words[k]["t"] < t:
            words[k]["dips"].append((round(t - words[k]["end"], 3), width))
    return words, dips, unparsed, (half, T)


def cycle_of(words):
    """(p, anchor): words repeat with period p (by bit count); anchor = a word with the most bits."""
    n = [w["n"] for w in words]
    for p in range(1, 21):
        same = sum(a == b for a, b in zip(n, n[p:]))
        if len(n) > 2 * p and same >= 0.95 * (len(n) - p):
            break
    else:
        return None, None
    tail = n[-p:]                       # settled part of the recording
    anchor = (len(n) - p) + tail.index(max(tail))
    return p, anchor % p


def spec_reading(w):
    """v339-physical.md §3.4, for comparison only (not used by the decoder)."""
    b = w["bits"]
    if w["n"] == 9:
        return "addr %d sw %s thr %2d ta %s" % (int(b[0:3], 2), b[3], int(b[4:8], 2), b[8])
    if w["n"] == 12:
        return "value %2d word %2d addr %d" % (int(b[0:4][::-1], 2), int(b[4:9][::-1], 2), int(b[9:12][::-1], 2))
    if w["n"] == 7:
        return "active %s parity %s" % (b[:6], b[6])
    if w["n"] == 8:
        return "ack mask (bit 0 first) %s" % b
    return ""


def fmt_word(w, spec=False):
    dips = " ".join("+%g/%g" % d for d in w["dips"])
    return "%10.3f ms  n=%2d  %-12s  period %-8s gap %-8s dips %s%s" % (
        w["t"] / 1000, w["n"], w["bits"], "%g" % w["period"] if "period" in w else "-",
        "%g" % w["gap"] if "gap" in w else "-", dips or "-",
        ("   | " + spec_reading(w)) if spec else "")


def timeline(events):
    """Inputs, serial bursts, lamps, beeps, in time order."""
    out, ser = [], None
    lamps = {}
    for m in events:
        t = m["t"]
        if "rx" in m or "tx" in m:
            d = "rx" if "rx" in m else "tx"
            if ser and ser[1] == d and t - ser[3] < 2000:
                ser[2] += m[d]
                ser[3] = t
                continue
            if ser:
                out.append(ser)
            ser = [t, d, m[d], t]
            continue
        if "in" in m:
            out.append([t, "in", json.dumps(m["in"])])
        elif "lamp" in m:
            lamps[m["lamp"]] = m["v"]
            out.append([t, "lamps", " ".join(x if lamps.get(x) else "." for x in ("L1", "L2", "L3", "L4", "L5"))])
        elif "beep_hz" in m:
            out.append([t, "beep", "%g Hz %g ms (TCCR2 %s)" % (m["beep_hz"], m["ms"], m["tccr2"])])
        elif "start_pulse" in m:
            out.append([t, "PD5", str(m["start_pulse"])])
    if ser:
        out.append(ser)
    out.sort(key=lambda r: r[0])
    last_rx_end = None
    lines = []
    for r in out:
        t, kind, text = r[:3]
        extra = ""
        if kind == "rx":
            last_rx_end = r[3]
        elif kind == "tx" and last_rx_end is not None:
            extra = "   first byte %+.1f us after the last host byte" % (t - last_rx_end)
        if kind in ("rx", "tx"):
            text = json.dumps(text) + extra
        lines.append("%10.3f ms  %-5s %s" % (t / 1000, {"rx": "host", "tx": "CU"}.get(kind, kind), text))
    return lines


def report(path, at_ms=None, all_words=False, spec=False):
    head, events = load(path)
    words, dips, unparsed, (half, T) = decode(rail_edges(events))
    print("# %s: %s" % (head["scenario"], head["what"]))
    print("rail: half bit %g us, bit %g us; %d words, %d dips, %d unparsed edges%s" % (
        half, T, len(words), len(dips), len(unparsed),
        (" (first at %.3f ms)" % (unparsed[0][0] / 1000)) if unparsed else ""))
    if all_words:
        for w in words:
            print(fmt_word(w, spec))
        return
    p, a = cycle_of(words)
    if p:
        idx = [i for i in range(len(words)) if i % p == a and i + p <= len(words) and "period" in words[i + p - 1]]
        if at_ms is not None:
            idx = [i for i in idx if words[i]["t"] <= at_ms * 1000] or idx[:1]
        s = idx[-1]
        cyc = words[s:s + p]
        print("\ncycle: %d words, %g us (from the word with the most bits, at %.3f ms)" % (
            p, sum(w["period"] for w in cyc), cyc[0]["t"] / 1000))
        for k, w in enumerate(cyc):
            print("  pos %d %s" % (k, fmt_word(w, spec)))
        print("\nbit strings seen per position (first seen, count):")
        for k in range(p):
            seen = {}
            for w in words[(a + k) % p::p]:
                seen.setdefault(w["bits"], [w["t"], 0])[1] += 1
            print("  pos %d: %s" % (k, ", ".join("%s @%.0f ms x%d" % (b, v[0] / 1000, v[1]) for b, v in seen.items())))
    print("\ntimeline:")
    for line in timeline(events):
        print("  " + line)


def diff(path_a, path_b, tol_us=1.0):
    """Rail words (bits, n, period) aligned on the first word with the most bits, serial bytes and
    their times relative to the host byte before them. Returns the number of differences."""
    res = []
    for path in (path_a, path_b):
        _, ev = load(path)
        words, *_ = decode(rail_edges(ev))
        p, a = cycle_of(words)
        res.append((words[a or 0:], [m for m in ev if "rx" in m or "tx" in m]))
    bad = 0
    (wa, sa), (wb, sb) = res
    for k, (x, y) in enumerate(zip(wa, wb)):
        if x["bits"] != y["bits"] or abs(x.get("period", 0) - y.get("period", 0)) > tol_us:
            bad += 1
            if bad <= 20:
                print("word %d: %s\n      vs %s" % (k, fmt_word(x), fmt_word(y)))
    if len(wa) != len(wb):
        print("word count: %d vs %d" % (len(wa), len(wb)))
    ta = ["%s%s" % ("<" if "rx" in m else ">", m.get("rx", m.get("tx"))) for m in sa]
    tb = ["%s%s" % ("<" if "rx" in m else ">", m.get("rx", m.get("tx"))) for m in sb]
    if ta != tb:
        bad += 1
        print("serial: %s\n    vs %s" % ("".join(ta), "".join(tb)))
    print("%d differences" % bad)
    return bad


def selftest():
    """Synthesize the V339 line code for known words (start bit 1 merged into the high gap) plus a
    dip, and check the decoder gives them back."""
    def wave(t0, bits, gap):
        e, t, lv = [], t0, 1
        seq = "1" + bits
        for i, b in enumerate(seq):     # each bit: first half then second half, 51 + 50 us
            first, second = (1, 0) if b == "1" else (0, 1)
            for lvl, dur in ((first, 51), (second, 50)):
                if i == 0 and lvl == 1:
                    continue            # the start bit's first half is the end of the gap
                if lvl != lv:
                    e.append((t, lvl))
                    lv = lvl
                t += dur
        if lv == 0:
            e.append((t, 1))
        return e, t + gap
    words = ["101100101", "000000110010", "1001000", "11111111", "000000000"]
    edges, t = [], 1000.0
    for w in words:
        e, t = wave(t, w, 6600)
        edges += e
        edges += [(t - 4000, 0), (t - 4000 + 47, 1)]      # a back-channel dip in the gap
    got, dips, unparsed, (half, T) = decode(sorted(edges))
    assert [w["bits"] for w in got] == words, [w["bits"] for w in got]
    assert len(dips) == len(words) and not unparsed and T == 101, (dips, unparsed, T)
    assert all(abs(w["period"] - (101 * w["n"] + 50 + 6600)) < 1 for w in got[:-1]), got
    print("selftest ok: %d words, %d dips, bit %g us" % (len(got), len(dips), T))


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--selftest" in args:
        selftest()
    elif args[:1] == ["diff"]:
        sys.exit(1 if diff(args[1], args[2]) else 0)
    else:
        at = float(args[args.index("--at") + 1]) if "--at" in args else None
        for path in [a for a in args if a.endswith(".jsonl")]:
            report(path, at, "--words" in args, "--spec" in args)
