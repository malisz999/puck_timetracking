# puck-timeregister

Register work time with the button of a [Puck.js](https://www.espruino.com/Puck.js) (v1).
Each finished activity goes to a plain-text time log and to Google Calendar.

## Button gestures

| Mode | Press | What happens | Puck light |
|---|---|---|---|
| idle | 3x | start registering, the CLI asks for the activity name | green blink every 5 s |
| work | 1x | log the activity, start the next one (asks for its name) | green blink |
| work | 2x | log the activity, start a break | red blink every 5 s |
| break | 2x | log the break, back to work (asks for the name) | green blink |
| work / break | 3x | log what is running and stop registering | red for 1 s, then off |

An activity with no name is logged as `work`. Breaks go only to the text log: they leave
an empty gap in the calendar. One press during a break does nothing.

**Blue means the Mac app is not connected.** The Puck then adds a blue flash to each heartbeat,
and a short blue flash to each press. Presses still count: the Puck switches its light at once,
keeps each press, and sends it when the app is back, with the time it was made. So you can take
the Puck away from the Mac, or close the laptop, and the log still gets the right times. The
Puck holds up to 50 presses this way.

Presses less than 0.4 s apart count as one gesture.

## Time log

`~/.puck-timeregister/timelog.txt` (change it with `--log`). The newest entry is on the first line,
and a blank line separates days:

```
2026-12-04 09:10:00 - 10:02:41   0:52:41  WORK   code review

2026-12-03 11:00:00 - 11:15:00   0:15:00  BREAK
2026-12-03 09:30:12 - 11:00:00   1:29:48  WORK   work
```

## Setup

### 1. Puck.js

```sh
uv run puck-timeregister upload                          # or: --device "Puck.js b3fc"
```

This writes [puck/timeregister.js](puck/timeregister.js) to the Puck's flash, so the code
survives a battery change. It checks what was stored, restarts the Puck, and lights the red LED
for 1 s to show the new code is running. Run it again after you change the Puck code.

- `upload --clean` first stops the running code and erases the Puck's whole flash. This removes
  older apps, including a `.varimg` left by an earlier `save()`, which would otherwise load at
  power-up next to this app.
- `puck-timeregister files` lists what is stored in the Puck's flash.
The Puck accepts one Bluetooth connection at a time, so close the Espruino Web IDE first.

You can also upload with the [Espruino Web IDE](https://www.espruino.com/ide/): paste the
file, pick **Flash** in the menu under the upload button, upload, then disconnect.

### 2. The Mac CLI

Needs Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```sh
uv sync
uv run puck-timeregister scan     # optional: your Puck shows up as "Puck.js xxxx"
```

The first time, macOS asks to allow Bluetooth for your terminal app (System Settings →
Privacy & Security → Bluetooth).

To make `puck-timeregister` a command you can run from anywhere: `uv tool install .`

### 3. Google Calendar (optional)

1. In the [Google Cloud console](https://console.cloud.google.com/), create a project (or pick one) and enable the **Google Calendar API**.
2. Set up the **OAuth consent screen** (Google Auth Platform). Fill in only the app name and the
   two email fields, and leave the logo and domains empty. Choose **Internal** if you use a
   Workspace account. Otherwise choose **External**, then under **Audience** add yourself as a
   test user. If **Publish app** is available, publish the app too. In "Testing" mode, Google
   cancels the sign-in after 7 days. When that happens, the app opens the browser sign-in again
   by itself.
3. Under **Credentials**, create an **OAuth client ID** of type **Desktop app** and download the JSON file.
4. Save it as `~/.puck-timeregister/credentials.json`.
5. Run `uv run puck-timeregister auth`. A browser window opens for sign-in; tick both permissions.
   The token is saved to `~/.puck-timeregister/token.json`.

Activities go to the calendar named **Time tracking**. Create it in Google Calendar first, or
choose another calendar with `--calendar <name or ID>`. `uv run puck-timeregister calendars`
lists the calendars you can use. The app never writes to your main calendar: if the calendar it
needs can't be found, it turns calendar sync off and keeps only the text log.

Without `credentials.json`, the app writes only the text log.

## Run

```sh
uv run puck-timeregister                       # Puck + text log + calendar
uv run puck-timeregister --no-calendar         # text log only
uv run puck-timeregister --calendar "Work log"  # another calendar than "Time tracking"
uv run puck-timeregister --device "Puck.js a1b2"   # pick one Puck if you have several
uv run puck-timeregister --no-puck             # no Bluetooth: type :1 :2 :3 for presses
```

When an activity starts, the CLI lists your 20 most recent activity names, newest first. It skips
repeats (ignoring upper and lower case) and the default `work`. Type a name and press Enter, or
press Enter alone for `work`. As you type, the rest of the newest matching name appears in grey,
and **Tab** fills it in. The prompt shows what is running: `idle >`, `break >`, or the activity
name. Typing a new name while an activity runs renames that activity. You can also type `:1`,
`:2` or `:3` at any time to act like button presses.

**Ctrl+C quits the app but not the tracking.** What is running is saved in
`~/.puck-timeregister/state.json`, and the next start resumes it from its original start time.
This also covers a crash or a restart of the Mac. To stop tracking, press the Puck 3x or type
`:3`. Only one copy of the app runs at a time.

**Reconnecting:** the app pings the Puck every 10 s. If the Puck stops answering, the app
drops the connection and reconnects. If the Puck hears no ping for 40 s, for example while the
laptop is closed, it drops the connection itself, so the Mac can find it again. After
reconnecting, the Puck sends the presses it kept, and the app sets the Puck's light to the
current mode. Connection details go to `~/.puck-timeregister/puck.log`.

`PUCK_TIMEREGISTER_HOME` sets a different folder in place of `~/.puck-timeregister`.

## Development

```sh
uv run pytest
```

- `puck/timeregister.js`: Puck firmware. It groups presses, sends `CLICK <n>` over the Bluetooth UART, and runs the LEDs for `setMode(...)`.
- `src/puck_timeregister/state.py`: the mode state machine, with no input or output.
- `src/puck_timeregister/timelog.py`: the text log, newest entry first.
- `src/puck_timeregister/gcal.py`: Google Calendar events.
- `src/puck_timeregister/ble.py`: the Bluetooth link to the Puck (Nordic UART service).
- `src/puck_timeregister/cli.py`: the CLI that connects all of the above.
