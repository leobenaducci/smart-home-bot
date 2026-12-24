#!/usr/bin/env python3
"""The long lane gives everybody a turn: an hour's call does not hold up a voice note.

Reads the class out of server.py, which cannot be imported without its model.

    python3 test/test_turns.py
"""
import re
import threading
import time
from collections import deque
from pathlib import Path

src = (Path(__file__).parent.parent / "parakeet/server.py").read_text(encoding="utf-8")
ns = {"threading": threading, "deque": deque}
exec(re.search(r"^class Turns:.*?(?=^# Two lanes)", src, re.S | re.M).group(0), ns)
lane, order, inside = ns["Turns"](), [], []


def job(name, stretches):
    for _ in range(stretches):
        with lane:
            inside.append(name)
            assert len(inside) == 1, "two at once"
            time.sleep(0.01)
            order.append(name)
            inside.pop()


call = threading.Thread(target=job, args=("call", 40))
call.start()
time.sleep(0.05)
note = threading.Thread(target=job, args=("note", 2))
began = len(order)
note.start()
note.join()
waited = len(order) - began
call.join()
assert waited <= 6, f"the note waited for {waited} stretches of the call"
assert order.count("call") == 40 and order.count("note") == 2
print(f"ok: a voice note was done after {waited} stretches, the call lost none")
