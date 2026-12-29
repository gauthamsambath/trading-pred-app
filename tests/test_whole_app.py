"""Start the practice market and the app as separate programs, the way the .bat files do."""

import asyncio
import json
import os
import subprocess
import sys
import urllib.request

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


async def connect():
    async with asyncio.timeout(40):
        while True:
            try:
                return await websockets.connect(f"ws://127.0.0.1:{PORT}/live", origin=URL)
            except OSError:
                await asyncio.sleep(0.3)


async def until(window, ready) -> dict:
    async with asyncio.timeout(20):
        while True:
            state = json.loads(await window.recv())
            if "problem" not in state and ready(state):
                return state


async def trade_once() -> None:
    async with await connect() as window:
        state = await until(window, lambda s: s["sides"]["call"]["price"])
        assert state["source"] == {"real": False, "text": "Simulated prices and signals"}
        call = state["sides"]["call"]
        paid = next(row["ask"] for row in call["chain"] if row["strike"] == call["strike"])
        buy = {"type": "buy", "side": "call", "strike": call["strike"], "price": paid, "lots": 1}
        await window.send(json.dumps(buy))
        state = await until(window, lambda s: s["position"])
        assert state["sides"]["call"]["status"] == "HOLD"
        await asyncio.to_thread(jump, -1.5)
        state = await until(window, lambda s: s["sides"]["call"]["status"] == "SELL")
        assert "stop was hit" in state["sides"]["call"]["why"]
        await window.send(json.dumps({"type": "sell", "price": state["position"]["bid"]}))
        state = await until(window, lambda s: s["trades"])
        assert state["day"]["result"] < 0 and state["position"] is None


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
        assert list((tmp_path / "data" / "mock").rglob("journal/*.json"))
    except BaseException:
        log.seek(0)
        print(log.read())
        raise
    finally:
        for program in programs:
            program.kill()
            program.wait()
        log.close()
