"""Bluetooth LE link to the Puck.js over the Nordic UART service that Espruino exposes."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Callable

from bleak import BleakClient, BleakScanner

NUS_RX = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"  # we write here
NUS_TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"  # Puck notifies here
CHUNK = 20  # bytes per write, safe for the default BLE MTU

GESTURE_RE = re.compile(r"G (\d+) (\d+) ([\d.]+)")  # id, presses, age in seconds
ECHO_OFF = "\x10"  # Espruino: a line starting with DLE is not echoed back

PING_EVERY_S = 10  # the Puck drops the link itself after 40 s without a ping
PONG_TIMEOUT_S = 5
MISSED_PONGS = 2  # then the link counts as dead
STEP_TIMEOUT_S = 20  # any single Bluetooth operation

log = logging.getLogger("puck_timeregister.ble")


class LinkDead(Exception):
    pass


class PuckLink:
    """Keeps a live connection to the Puck: finds it, checks it with pings, reconnects."""

    def __init__(
        self,
        name_prefix: str,
        on_gesture: Callable[[int, int, float], None],
        on_status: Callable[[str], None],
        on_synced: Callable[[], None],
    ) -> None:
        self.name_prefix = name_prefix
        self.on_gesture = on_gesture  # (gesture id, presses, seconds ago)
        self.on_status = on_status
        self.on_synced = on_synced  # after (re)connecting, once queued gestures are in
        self._client: BleakClient | None = None
        self._buffer = ""
        self._pong = asyncio.Event()
        self._write_lock = asyncio.Lock()

    async def run(self) -> None:
        """Find the Puck, stay connected, and reconnect whenever the link drops or goes quiet."""
        searching_reported = False
        while True:
            try:
                found = await self._session()
                if found:
                    searching_reported = False
                elif not searching_reported:
                    self.on_status("Looking for the Puck (tracking goes on here meanwhile)...")
                    searching_reported = True
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # BLE errors are transient: log and retry
                log.warning("session error: %r", exc)
            await asyncio.sleep(2)

    async def _session(self) -> bool:
        device = await BleakScanner.find_device_by_filter(
            lambda d, ad: (ad.local_name or d.name or "").startswith(self.name_prefix),
            timeout=10,
        )
        if device is None:
            log.debug("scan: Puck not found")
            return False

        loop = asyncio.get_running_loop()
        disconnected = asyncio.Event()
        client = BleakClient(device, disconnected_callback=lambda _: loop.call_soon_threadsafe(disconnected.set))
        log.info("connecting to %s", device.name or device.address)
        try:
            await asyncio.wait_for(client.connect(), STEP_TIMEOUT_S)
            self._buffer = ""
            await asyncio.wait_for(client.start_notify(NUS_TX, self._on_data), STEP_TIMEOUT_S)
            self._client = client
            await self._ping()  # the Puck re-sends gestures it kept while we were away
            self.on_status(f"Puck connected ({device.name or device.address})")
            self.on_synced()
            reason = await self._keep_alive(disconnected)
            log.info("link ended: %s", reason)
            self.on_status(f"Puck connection lost ({reason}); tracking goes on here, reconnecting...")
        finally:
            self._client = None
            with contextlib.suppress(Exception):
                await asyncio.wait_for(client.disconnect(), 5)
        return True

    async def _keep_alive(self, disconnected: asyncio.Event) -> str:
        misses = 0
        while True:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(disconnected.wait(), PING_EVERY_S)
            if disconnected.is_set():
                return "disconnected"
            try:
                await self._ping()
                misses = 0
            except (TimeoutError, LinkDead, OSError) as exc:
                misses += 1
                log.warning("ping %d/%d failed: %r", misses, MISSED_PONGS, exc)
                if misses >= MISSED_PONGS:
                    return "no answer from the Puck"
            except Exception as exc:  # bleak raises its own errors on a broken link
                log.warning("ping failed: %r", exc)
                return f"error: {exc}"

    async def _ping(self) -> None:
        self._pong.clear()
        await self._call("ping()")
        await asyncio.wait_for(self._pong.wait(), PONG_TIMEOUT_S)

    def _on_data(self, _sender, data: bytearray) -> None:
        self._buffer += data.decode("utf-8", errors="replace")
        *lines, self._buffer = self._buffer.split("\n")
        for line in lines:
            if match := GESTURE_RE.search(line):
                gesture_id, presses, age = int(match.group(1)), int(match.group(2)), float(match.group(3))
                log.info("gesture %d: %d presses, %.1f s ago", gesture_id, presses, age)
                self.on_gesture(gesture_id, presses, age)
            elif "PONG" in line:
                self._pong.set()

    async def _call(self, js: str) -> None:
        """Run one line of JS on the Puck. Raises LinkDead when not connected."""
        client = self._client
        if client is None or not client.is_connected:
            raise LinkDead("not connected")
        data = f"{ECHO_OFF}{js}\n".encode()
        async with self._write_lock:
            for i in range(0, len(data), CHUNK):
                await asyncio.wait_for(client.write_gatt_char(NUS_RX, data[i : i + CHUNK], response=True), 5)

    async def set_mode(self, mode: str) -> None:
        """Switch the Puck's LEDs. Skipped while disconnected: sent again after reconnecting."""
        with contextlib.suppress(LinkDead):
            await self._call(f'setMode("{mode}")')

    async def ack(self, gesture_id: int) -> None:
        """Tell the Puck a gesture is applied. Skipped while disconnected: the Puck re-sends it."""
        with contextlib.suppress(LinkDead):
            await self._call(f"ack({gesture_id})")

    async def disconnect(self) -> None:
        if self._client is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._client.disconnect(), 5)


class UploadError(Exception):
    pass


class EspruinoConsole:
    """Runs JavaScript on the Puck over the Bluetooth UART, the same console the Web IDE uses."""

    def __init__(self, name_prefix: str, on_status: Callable[[str], None]) -> None:
        self.name_prefix = name_prefix
        self.on_status = on_status
        self._client: BleakClient | None = None
        self._output = ""
        self._got_output = asyncio.Event()

    async def __aenter__(self) -> EspruinoConsole:
        device = await BleakScanner.find_device_by_filter(
            lambda d, ad: (ad.local_name or d.name or "").startswith(self.name_prefix), timeout=10
        )
        if device is None:
            raise UploadError(
                f"no Puck named '{self.name_prefix}*' found: is the time register app "
                "or the Web IDE still connected to it?"
            )
        self.on_status(f"Connecting to {device.name or device.address}...")
        self._client = BleakClient(device)
        await self._client.connect()
        await self._client.start_notify(NUS_TX, self._on_data)
        await self.send("\x03")  # Ctrl-C: drop any half-typed input on the Puck
        await asyncio.sleep(0.3)
        return self

    async def __aexit__(self, *exc) -> None:
        if self._client is not None:
            await self._client.disconnect()

    def _on_data(self, _sender, data: bytearray) -> None:
        self._output += data.decode("utf-8", errors="replace")
        self._got_output.set()

    async def send(self, raw: str) -> None:
        data = raw.encode()
        for i in range(0, len(data), CHUNK):
            await self._client.write_gatt_char(NUS_RX, data[i : i + CHUNK], response=True)

    async def run(self, js: str, timeout: float = 5.0) -> str:
        """Run one line of JS and return what it printed before the done marker."""
        self._output = ""
        marker = "<<done>>"
        await self.send(f'{ECHO_OFF}{js};Bluetooth.println("{marker}")\n')
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while marker not in self._output:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise UploadError(f"no answer from the Puck to: {js[:60]}... (got {self._output!r})")
            self._got_output.clear()
            try:
                await asyncio.wait_for(self._got_output.wait(), remaining)
            except TimeoutError:
                pass
        reply = self._output.split(marker)[0]
        if "Uncaught" in reply:
            raise UploadError(f"the Puck reported an error: {reply.strip()}")
        return reply

    async def version(self) -> str:
        return (await self.run("Bluetooth.print(process.env.VERSION)")).strip().splitlines()[-1]

    async def files(self) -> list[tuple[str, int]]:
        """Files in the Puck's flash storage, with their sizes in bytes."""
        js = (
            'var s=require("Storage");'
            "Bluetooth.print(JSON.stringify(s.list().map(function(f){return [f,(s.read(f)||'').length];})))"
        )
        reply = await self.run(js, timeout=10)
        start, end = reply.find("["), reply.rfind("]")
        if start < 0:
            raise UploadError(f"could not read the file list: {reply!r}")
        return [(name, size) for name, size in json.loads(reply[start : end + 1])]


async def list_files(name_prefix: str, on_status: Callable[[str], None]) -> list[tuple[str, int]]:
    async with EspruinoConsole(name_prefix, on_status) as puck:
        on_status(f"Espruino firmware {await puck.version()}")
        return await puck.files()


async def upload(name_prefix: str, code: str, on_status: Callable[[str], None], clean: bool = False) -> None:
    """Write `code` to the Puck's boot file in flash (like the Web IDE's "Flash" option) and run it.

    With `clean`, first stop the running code and erase every file in flash, so nothing from an
    earlier app is left behind.
    """
    if not code.isascii():
        raise UploadError("the Puck code must be plain ASCII")

    storage = 'require("Storage")'
    async with EspruinoConsole(name_prefix, on_status) as puck:
        on_status(f"Espruino firmware {await puck.version()}")

        if clean:
            old = await puck.files()
            on_status("Removing: " + (", ".join(f"{n} ({s} B)" for n, s in old) or "nothing stored"))
            await puck.send(f"{ECHO_OFF}reset()\n")  # stop the running code, clear RAM
            await asyncio.sleep(1.5)
            await puck.run(f"{storage}.eraseAll()", timeout=30)
            left = await puck.files()
            if left:
                raise UploadError(f"files still in flash after erasing: {left}")
            on_status("Flash erased")

        part = 256
        for offset in range(0, len(code), part):
            chunk = json.dumps(code[offset : offset + part])
            size = f",0,{len(code)}" if offset == 0 else f",{offset}"
            await puck.run(f'{storage}.write(".bootcde",{chunk}{size})')
        on_status(f"Wrote {len(code)} bytes to flash as .bootcde (runs at every power-up)")

        stored = await puck.run(f'Bluetooth.print({storage}.read(".bootcde"))', timeout=10)
        if code.strip() not in stored.replace("\r\n", "\n"):
            raise UploadError("what the Puck stored does not match the file")
        on_status("Checked: the stored copy matches the file")

        await puck.send(f"{ECHO_OFF}load()\n")  # restart and run the new boot code
        await asyncio.sleep(2)
        await puck.run('setMode("work");setMode("stop")')  # 1 s red flash: the new code is running
        on_status("New code is running (the red LED lit for 1 s)")


async def scan(timeout: float = 5.0) -> list[tuple[str, str, int]]:
    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    rows = []
    for device, adv in found.values():
        name = adv.local_name or device.name
        if name:
            rows.append((name, device.address, adv.rssi))
    return sorted(rows, key=lambda r: -r[2])
