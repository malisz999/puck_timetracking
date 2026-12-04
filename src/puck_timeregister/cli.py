"""Command-line app: wires the Puck button to the time log and Google Calendar."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import re
import shutil
import signal
import sys
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path

from puck_timeregister.gcal import DEFAULT_CALENDAR, CalendarNotConfigured, GoogleCalendar
from puck_timeregister.state import DEFAULT_ACTIVITY_NAME, Entry, Kind, Mode, Outcome, Tracker
from puck_timeregister.store import AlreadyRunning, StateFile, single_instance
from puck_timeregister.timelog import TimeLog, format_duration

log = logging.getLogger("puck_timeregister")

HOME = Path(os.environ.get("PUCK_TIMEREGISTER_HOME", Path.home() / ".puck-timeregister"))
PUCK_CODE = Path(__file__).resolve().parents[2] / "puck" / "timeregister.js"
SIMULATED_PRESS = re.compile(r"^:(\d)$")
NAME_PROMPT = f"Activity name (Enter = {DEFAULT_ACTIVITY_NAME}): "
RECENT_LIMIT = 20


def now() -> datetime:
    return datetime.now().astimezone().replace(microsecond=0)


def columns(names: list[str], indent: str = "  ") -> str:
    """Lay names out in columns, newest first reading left to right."""
    width = max(len(n) for n in names) + 3
    per_row = max(1, min(4, (shutil.get_terminal_size().columns - len(indent)) // width))
    rows = (names[i : i + per_row] for i in range(0, len(names), per_row))
    return "\n".join(indent + "".join(n.ljust(width) for n in row).rstrip() for row in rows)


class Console:
    """Prints status lines. With `inline_prompt`, it also redraws the plain name prompt after them
    (the interactive terminal prompt redraws itself)."""

    def __init__(self, inline_prompt: bool = True) -> None:
        self.inline_prompt = inline_prompt
        self._prompt: str | None = None

    def say(self, message: str) -> None:
        self.show(f"[{datetime.now():%H:%M:%S}] {message}")

    def show(self, text: str) -> None:
        if self._prompt is not None:
            sys.stdout.write("\n")
        print(text)
        if self._prompt is not None:
            sys.stdout.write(self._prompt)
        sys.stdout.flush()

    def ask(self, prompt: str) -> None:
        if not self.inline_prompt:
            return
        self._prompt = prompt
        sys.stdout.write(prompt)
        sys.stdout.flush()

    def answered(self) -> None:
        self._prompt = None

    def close_prompt(self) -> None:
        if self._prompt is not None:
            sys.stdout.write("\n")
            self._prompt = None


class App:
    def __init__(
        self,
        timelog: TimeLog,
        calendar: GoogleCalendar | None,
        device_prefix: str | None,
        state: StateFile,
    ) -> None:
        self.state = state
        saved = state.load()
        self.tracker = Tracker.restore(saved.get("tracker", {}))
        # Puck gesture ids already applied: the Puck re-sends until it hears an ack, so a
        # gesture can arrive twice (also across app restarts).
        self.applied: deque[int] = deque(saved.get("applied", []), maxlen=200)
        self.console = Console()
        self.timelog = timelog
        self.calendar = calendar
        self.device_prefix = device_prefix
        self.puck = None
        self.events: asyncio.Queue[tuple[str, object]] = asyncio.Queue()
        self._executor = ThreadPoolExecutor(max_workers=1)
        self._tasks: set[asyncio.Task] = set()
        self._stdin_buffer = ""
        self.keyboard = False
        self.terminal = None  # interactive prompt, when stdin is a terminal
        # a new activity started and has no name yet (also true for a resumed unnamed one)
        self.awaiting_name = self.tracker.mode is Mode.WORK and self.tracker.current_title == DEFAULT_ACTIVITY_NAME
        self.recent: list[str] = []  # recent activity names, newest first

    def _save(self) -> None:
        self.state.save({"tracker": self.tracker.snapshot(), "applied": list(self.applied)})

    # ---- lifecycle -------------------------------------------------------

    async def run(self) -> None:
        with contextlib.ExitStack() as stack:
            input_task = self._start_input(stack)
            try:
                await self._run()
            finally:
                if input_task is not None:
                    input_task.cancel()
                    await asyncio.gather(input_task, return_exceptions=True)

    def _start_input(self, stack: contextlib.ExitStack) -> asyncio.Task | None:
        """Read the keyboard: an interactive prompt in a terminal, plain lines from a pipe."""
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, self.events.put_nowait, ("quit", None))
        self.recent = self.timelog.recent_activities(RECENT_LIMIT)

        if sys.stdin.isatty():
            from prompt_toolkit.patch_stdout import patch_stdout

            from puck_timeregister.prompt import TerminalInput, make_session

            session = make_session(lambda: self.recent, lambda: self.tracker.mode is Mode.WORK)
            self.terminal = TerminalInput(
                session,
                self._prompt_message,
                on_line=lambda line: self.events.put_nowait(("line", line)),
                on_quit=lambda: self.events.put_nowait(("quit", None)),
            )
            stack.enter_context(patch_stdout(raw=True))  # status lines print above the prompt
            self.console.inline_prompt = False
            self.keyboard = True
            return asyncio.create_task(self.terminal.run())

        try:
            loop.add_reader(sys.stdin.fileno(), self._read_stdin)
            self.keyboard = True
        except (OSError, ValueError):  # no usable stdin, e.g. started in the background
            if self.device_prefix is None:
                raise SystemExit("Error: --no-puck needs keyboard input, but stdin can't be read")
            self.console.say(f"No keyboard input: every activity is named '{DEFAULT_ACTIVITY_NAME}'.")
        return None

    def _prompt_message(self) -> str:
        if self.tracker.mode is Mode.WORK:
            return NAME_PROMPT if self.awaiting_name else f"{self.tracker.current_title} > "
        if self.tracker.mode is Mode.BREAK:
            return "break > "
        return "idle > "

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        if self.calendar is not None:
            await self._connect_calendar()

        puck_task = None
        if self.device_prefix is not None:
            from puck_timeregister.ble import PuckLink

            def post(kind: str):
                return lambda *value: loop.call_soon_threadsafe(self.events.put_nowait, (kind, value))

            self.puck = PuckLink(
                self.device_prefix,
                on_gesture=post("gesture"),
                on_status=post("status"),
                on_synced=post("synced"),
            )
            puck_task = asyncio.create_task(self.puck.run())
            self.console.say(f"Looking for a Puck named '{self.device_prefix}*'...")

        if self.tracker.mode is not Mode.IDLE:
            since = self.tracker.since
            self.console.say(
                f"Resumed {self.tracker.mode.value.upper()} '{self.tracker.current_title}', "
                f"running since {since:%Y-%m-%d %H:%M:%S} ({format_duration(now() - since)})"
            )
            if self.awaiting_name and self.keyboard:
                self._ask_name()
        self.console.say(
            "Press the Puck button 3x to start or stop. Type :1 :2 :3 to simulate presses. "
            "Ctrl+C quits the app; tracking goes on and resumes when you start it again."
        )

        while True:
            kind, value = await self.events.get()
            if kind == "quit":
                break
            if kind == "gesture":
                gesture_id, clicks, age = value
                self._on_gesture(clicks, now() - timedelta(seconds=age), gesture_id)
            elif kind == "line":
                self._on_line(str(value))
            elif kind == "status":
                self.console.say(str(value[0]))
            elif kind == "synced":
                self._send_to_puck(self._puck_mode())  # after the kept gestures are applied
            if self.terminal is not None:
                self.terminal.refresh()  # the prompt text follows the mode

        await self._shutdown(puck_task)

    async def _shutdown(self, puck_task: asyncio.Task | None) -> None:
        self.console.close_prompt()
        self._save()
        if self.tracker.mode is not Mode.IDLE:
            self.console.say(
                f"Quit. Still tracking '{self.tracker.current_title}' since {self.tracker.since:%H:%M:%S}: "
                "start the app again to go on, or press the Puck 3x to stop."
            )
        if self._tasks:
            self.console.say("Finishing calendar updates...")
            await asyncio.wait(self._tasks, timeout=20)
        if puck_task is not None:
            puck_task.cancel()
            await asyncio.gather(puck_task, return_exceptions=True)
            await self.puck.disconnect()
        self._executor.shutdown(wait=False, cancel_futures=True)

    async def _connect_calendar(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(self._executor, self.calendar.connect)
            self.console.say(f"Google Calendar connected: activities go to '{self.calendar.calendar_name}'")
        except CalendarNotConfigured as exc:
            self.console.say(f"Google Calendar off, text log only: {exc}")
            self.calendar = None
        except Exception as exc:
            self.console.say(f"Google Calendar not reachable yet, will retry per entry: {exc}")

    # ---- input -----------------------------------------------------------

    def _read_stdin(self) -> None:
        data = os.read(sys.stdin.fileno(), 4096)
        if not data:
            asyncio.get_running_loop().remove_reader(sys.stdin.fileno())
            if self.device_prefix is None:  # keyboard-only run: end of input ends the session
                self.events.put_nowait(("quit", None))
            return
        self._stdin_buffer += data.decode("utf-8", errors="replace")
        *lines, self._stdin_buffer = self._stdin_buffer.split("\n")
        for line in lines:
            self.events.put_nowait(("line", line.rstrip("\r")))

    def _on_line(self, line: str) -> None:
        self.console.answered()
        press = SIMULATED_PRESS.match(line.strip())
        if press:
            self._on_gesture(int(press.group(1)))
        elif self.tracker.mode is Mode.WORK:
            if not line.strip() and not self.awaiting_name:
                return  # a stray Enter keeps the name already given
            self.tracker.set_name(line)
            self.awaiting_name = False
            self._save()
            self.console.say(f"Activity: {self.tracker.current_title}")
        elif line.strip():
            if self.tracker.mode is Mode.BREAK:
                self.console.say("On a break: press twice to get back to work.")
            else:
                self.console.say("Not registering: press 3x to start.")

    def _on_gesture(self, clicks: int, when: datetime | None = None, gesture_id: int | None = None) -> None:
        """Apply a gesture: from the Puck (with its id, maybe pressed a while ago) or typed."""
        if gesture_id is not None and gesture_id in self.applied:
            log.info("gesture %d again: already applied", gesture_id)
        else:
            when = when or now()
            if (now() - when).total_seconds() > 3:
                self.console.say(f"{clicks}x press made at {when:%H:%M:%S} while the Puck was away")
            self._apply(self.tracker.gesture(clicks, when), clicks)
            if gesture_id is not None:
                self.applied.append(gesture_id)
        self._save()  # before the ack: if we crash in between, the Puck re-sends
        if gesture_id is not None and self.puck is not None:
            self._spawn(self.puck.ack(gesture_id))

    # ---- effects ---------------------------------------------------------

    def _apply(self, outcome: Outcome, clicks: int) -> None:
        if outcome.finished is None and outcome.mode is None and not outcome.ask_name:
            if clicks:
                self.console.say(f"{clicks}x press: nothing to do in {self.tracker.mode.value} mode")
            return

        self.console.close_prompt()
        if outcome.finished is not None:
            self._record(outcome.finished)

        if outcome.mode is not None:
            self._send_to_puck(self._puck_mode() if outcome.mode is not Mode.IDLE else "stop")
            if outcome.mode is Mode.WORK:
                self.console.say("WORK: green light" + (" (break over)" if outcome.finished else ""))
            elif outcome.mode is Mode.BREAK:
                self.console.say("BREAK: red light")
            else:
                self.console.say("Time registering stopped.")
        elif outcome.ask_name:
            self.console.say("Next activity")

        self.awaiting_name = outcome.ask_name or (self.awaiting_name and self.tracker.mode is Mode.WORK)
        if outcome.ask_name and self.keyboard:
            self._ask_name()

    def _ask_name(self) -> None:
        self.recent = self.timelog.recent_activities(RECENT_LIMIT)
        if self.recent:
            self.console.show("Recent activities (type the start, Tab completes):\n" + columns(self.recent))
        if self.terminal is not None:
            self.terminal.refresh(clear=True)  # drop text typed for the previous activity
        else:
            self.console.ask(NAME_PROMPT)

    def _record(self, entry: Entry) -> None:
        line = self.timelog.add(entry)
        self.console.say(f"Logged  {line}")
        if self.calendar is not None and entry.kind is Kind.ACTIVITY:
            self._spawn(self._to_calendar(entry))

    async def _to_calendar(self, entry: Entry) -> None:
        loop = asyncio.get_running_loop()
        try:
            await loop.run_in_executor(self._executor, self.calendar.add, entry)
            self.console.say(f"Calendar: added '{entry.title}'")
        except Exception as exc:
            self.console.say(f"Calendar error, '{entry.title}' is only in the text log: {exc}")

    def _send_to_puck(self, mode: str) -> None:
        if self.puck is not None:
            self._spawn(self._safe_set_mode(mode))

    async def _safe_set_mode(self, mode: str) -> None:
        try:
            await self.puck.set_mode(mode)
        except Exception as exc:
            self.console.say(f"Could not update the Puck light: {exc}")

    def _puck_mode(self) -> str:
        return self.tracker.mode.value

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


# ---- command line ------------------------------------------------------------


def _calendar(args: argparse.Namespace) -> GoogleCalendar:
    return GoogleCalendar(HOME / "credentials.json", HOME / "token.json", args.calendar)


def _log_to_file(path: Path) -> None:
    """Connection details go to a file (not the screen), to look into problems afterwards."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("puck_timeregister")
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def cmd_run(args: argparse.Namespace) -> None:
    try:
        lock = single_instance(HOME / "app.lock")
    except AlreadyRunning:
        sys.exit("The time register is already running in another terminal.")
    with lock:
        _log_to_file(HOME / "puck.log")
        calendar = None if args.no_calendar else _calendar(args)
        timelog = TimeLog(Path(args.log).expanduser())
        print(f"Time log: {timelog.path}")
        log.info("app start")
        app = App(timelog, calendar, None if args.no_puck else args.device, StateFile(HOME / "state.json"))
        asyncio.run(app.run())
        log.info("app quit")


def cmd_auth(args: argparse.Namespace) -> None:
    cal = _calendar(args)
    try:
        cal.connect()
    except CalendarNotConfigured as exc:
        sys.exit(f"Error: {exc}")
    print(f"Signed in. Token saved to {cal.token_path}")
    print(f"Activities will go to calendar '{cal.calendar_name}' ({cal.calendar_id})")
    print(f"Wrong account? Delete {cal.token_path} and run auth again.")


def cmd_calendars(args: argparse.Namespace) -> None:
    cal = _calendar(args)
    try:
        rows = cal.calendars()
    except CalendarNotConfigured as exc:
        sys.exit(f"Error: {exc}")
    for c in rows:
        name = c.get("summaryOverride") or c.get("summary", "")
        note = "  (main calendar: never used)" if c.get("primary") else ""
        print(f"{name:<30} {c['id']}{note}")


def cmd_scan(args: argparse.Namespace) -> None:
    from puck_timeregister.ble import scan

    rows = asyncio.run(scan(args.timeout))
    if not rows:
        print("No named Bluetooth devices found.")
    for name, address, rssi in rows:
        print(f"{rssi:>5} dBm  {name:<24} {address}")


def cmd_upload(args: argparse.Namespace) -> None:
    from puck_timeregister.ble import UploadError, upload

    path = Path(args.file).expanduser()
    if not path.exists():
        sys.exit(f"Error: {path} not found (use --file)")
    try:
        asyncio.run(upload(args.device, path.read_text(encoding="utf-8"), print, clean=args.clean))
    except UploadError as exc:
        sys.exit(f"Upload failed: {exc}")
    print("Done. The Puck runs the time register code from flash.")


def cmd_files(args: argparse.Namespace) -> None:
    from puck_timeregister.ble import UploadError, list_files

    try:
        files = asyncio.run(list_files(args.device, print))
    except UploadError as exc:
        sys.exit(f"Error: {exc}")
    if not files:
        print("Flash storage is empty.")
    for name, size in files:
        print(f"{size:>7} B  {name}")


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0].startswith("-") and argv[0] not in ("-h", "--help"):
        argv = ["run", *argv]

    parser = argparse.ArgumentParser(prog="puck-timeregister", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="register time with the Puck button (default)")
    run.add_argument("--device", default="Puck.js", help="Bluetooth name prefix of the Puck (default: %(default)s)")
    run.add_argument("--log", default=str(HOME / "timelog.txt"), help="time log file (default: %(default)s)")
    run.add_argument("--calendar", default=DEFAULT_CALENDAR, help="name or ID of the calendar for activities (default: %(default)s)")
    run.add_argument("--no-calendar", action="store_true", help="only write the text log")
    run.add_argument("--no-puck", action="store_true", help="no Bluetooth: use :1 :2 :3 on the keyboard")
    run.set_defaults(func=cmd_run)

    auth = sub.add_parser("auth", help="sign in to Google Calendar and save the token")
    auth.add_argument("--calendar", default=DEFAULT_CALENDAR, help="name or ID of the calendar for activities (default: %(default)s)")
    auth.set_defaults(func=cmd_auth)

    cals = sub.add_parser("calendars", help="list the Google calendars you can add events to")
    cals.set_defaults(func=cmd_calendars, calendar=DEFAULT_CALENDAR)

    scan = sub.add_parser("scan", help="list nearby Bluetooth devices to find your Puck's name")
    scan.add_argument("--timeout", type=float, default=5.0)
    scan.set_defaults(func=cmd_scan)

    upload = sub.add_parser("upload", help="write the Puck code to the Puck's flash over Bluetooth")
    upload.add_argument("--device", default="Puck.js", help="Bluetooth name prefix of the Puck (default: %(default)s)")
    upload.add_argument("--file", default=str(PUCK_CODE), help="Puck code to upload (default: %(default)s)")
    upload.add_argument("--clean", action="store_true", help="erase everything in the Puck's flash first")
    upload.set_defaults(func=cmd_upload)

    files = sub.add_parser("files", help="list the files in the Puck's flash storage")
    files.add_argument("--device", default="Puck.js", help="Bluetooth name prefix of the Puck (default: %(default)s)")
    files.set_defaults(func=cmd_files)

    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
