"""Start the practice market and the app as separate programs, the way the .bat files do."""

import asyncio
import json
import os
import subprocess
import sys
import urllib.request

import pytest
import websockets

from collector.config import MOCK_PORT
from display.server import PORT

URL = f"http://127.0.0.1:{PORT}"


def start(module: str, home, log, *arguments: str) -> subprocess.Popen:
    environment = os.environ | {"UPSTOX_SOURCE": "mock", "COLLECTOR_HOME": str(home)}
    return subprocess.Popen(
        [sys.executable, "-m", module, *arguments],
        env=environment,
        stdout=log,
        stderr=subprocess.STDOUT,
    )


def jump(percent: float) -> None:
    body = json.dumps({"jump_percent": percent}).encode()
    address = f"http://127.0.0.1:{MOCK_PORT}/mock/control"
    urllib.request.urlopen(urllib.request.Request(address, body, method="POST"), timeout=5).close()


async def connect(path: str):
    async with asyncio.timeout(40):
        while True:
            try:
                return await websockets.connect(f"ws://127.0.0.1:{PORT}{path}", origin=URL)
            except OSError:
                await asyncio.sleep(0.3)


async def until(window, ready) -> dict:
    async with asyncio.timeout(20):
        while True:
            state = json.loads(await window.recv())
            if "problem" not in state and ready(state):
                return state


async def trade_once() -> None:
    """Buy in the paper window, and sell from the signal screen that follows it."""
    async with await connect("/live") as signals, await connect("/paper/live") as paper:
        state = await until(signals, lambda s: s["sides"]["call"]["price"])
        assert state["source"] == {"real": False, "text": "Simulated prices and signals"}
        assert state["following"] == "paper"
        cash = state["day"]["capital"]
        account = await until(paper, lambda s: affordable(s, cash))
        strike = affordable(account, cash)
        order = {"side": "call", "strike": strike, "lots": 1, "limit": None}
        await paper.send(json.dumps({"type": "buy"} | order))
        state = await until(signals, lambda s: s["position"])
        assert state["sides"]["call"]["status"] == "HOLD"
        assert state["position"]["strike"] == strike
        await asyncio.to_thread(jump, -1.5)
        state = await until(signals, lambda s: s["sides"]["call"]["status"] == "SELL")
        assert "stop was hit" in state["sides"]["call"]["why"]
        await signals.send(json.dumps({"type": "sell_paper"}))
        state = await until(signals, lambda s: s["trades"])
        assert state["position"] is None
        account = await until(paper, lambda s: [o["state"] for o in s["orders"]] == ["filled"] * 2)
        assert state["day"]["result"] < 0
        assert state["day"]["result"] == pytest.approx(account["account"]["result"])


def affordable(state: dict, cash: float) -> float | None:
    """With room to spare, because the price moves before the order fills."""
    rows = [r for r in state["chain"] if r["call"] and r["call"]["ask"]]
    return next(
        (r["strike"] for r in rows if r["call"]["ask"] * state["lot_size"] < 0.9 * cash), None
    )


def test_buy_hold_and_sell_in_the_running_app(tmp_path):
    log = (tmp_path / "output.txt").open("w+", encoding="utf-8")
    programs = [start("mock_upstox.cli", tmp_path, log)]
    try:
        # The app waits for nothing at the start, so give the market time to open.
        for _ in range(100):
            try:
                jump(0)
                break
            except OSError:
                asyncio.run(asyncio.sleep(0.2))
        programs.append(start("display.cli", tmp_path, log, "--no-window"))
        asyncio.run(trade_once())
        practice = tmp_path / "data" / "mock" / "live"
        rows = [json.loads(x) for f in practice.glob("signals/*") for x in f.open()]
        assert {"signal", "fill", "trade"} <= {row["type"] for row in rows}
        assert list(practice.glob("journal/*-paper.json")) and list(practice.glob("paper/*.json"))
        # Practice must never reach the folder that holds real prices.
        assert not (tmp_path / "data" / "live").exists()
    except BaseException:
        log.seek(0)
        print(log.read())
        raise
    finally:
        for program in programs:
            program.kill()
            program.wait()
        log.close()
