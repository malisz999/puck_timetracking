// Puck.js time register: button input and LED feedback.
//
// The Mac app keeps the time-tracking state. This code:
//   * groups quick presses into one gesture and sends it as "G <id> <presses> <age seconds>".
//     A gesture stays queued until the app confirms it with ack(id), so presses made while the
//     app is out of reach are sent when it is back, with their age, and nothing is lost.
//   * shows the mode on the LEDs: green blink = work, red blink = break, 1 s red = stopped.
//     It switches the LEDs itself right away; the app confirms with setMode(...).
//     A blue flash with the heartbeat means the app is not connected.
//   * drops a connection on which the app has gone quiet (no ping() for SILENT_LINK_S), for
//     example after the Mac went to sleep, so that the Puck advertises again and the Mac can
//     reconnect.
//
// Upload with `puck-timeregister upload` (or the Espruino Web IDE, to Flash).

var CLICK_GAP_MS = 400;     // presses closer together than this form one gesture
var BLINK_EVERY_MS = 5000;  // heartbeat interval in work / break mode
var BLINK_MS = 80;          // heartbeat flash length
var STOP_MS = 1000;         // long red flash when tracking stops
var SILENT_LINK_S = 40;     // the app pings every 10 s
var MAX_PENDING = 50;       // oldest unconfirmed gestures are dropped beyond this

var mode = "idle";
var clicks = 0;
var clickTimer;
var blinkTimer;
var pending = [];   // gestures not yet confirmed by the app: {id, n, t}
var nextId = Math.floor(Math.random() * 1000000) * 1000;  // differs per boot
var appConnected = false;  // the app has pinged on this connection
var lastPing = 0;          // getTime() of the app's last ping

function flash(led, ms) {
  led.set();
  setTimeout(function () { led.reset(); }, ms);
}

function heartbeat() {
  flash(mode === "work" ? LED2 : LED1, BLINK_MS);
  if (!appConnected) flash(LED3, BLINK_MS);  // blue: the app is not connected
}

// Called by the app with the real mode; also used for the Puck's own guess after a gesture.
function setMode(m) {
  if (blinkTimer) { clearInterval(blinkTimer); blinkTimer = undefined; }
  LED1.reset(); LED2.reset(); LED3.reset();
  if (m === "work" || m === "break") {
    mode = m;
    heartbeat();
    blinkTimer = setInterval(heartbeat, BLINK_EVERY_MS);
  } else {
    if (m === "stop" && mode !== "idle") flash(LED1, STOP_MS);  // no second flash if already shown
    mode = "idle";
  }
}

// The mode a gesture leads to, for instant LED feedback (the app has the final say).
function predict(n) {
  if (mode === "idle") return n === 3 ? "work" : null;
  if (n === 2) return mode === "work" ? "break" : "work";
  if (n === 3) return "stop";
  return null;
}

function send(g) {
  Bluetooth.println("G " + g.id + " " + g.n + " " + (getTime() - g.t).toFixed(1));
}

function gesture(n) {
  var next = predict(n);
  if (next) setMode(next);
  else if (n === 1 && mode === "work") flash(LED2, 300);  // next activity

  var g = { id: nextId++, n: n, t: getTime() };
  pending.push(g);
  if (pending.length > MAX_PENDING) pending.shift();
  if (appConnected) send(g);
  else flash(LED3, 300);  // blue: kept, sent when the app is back
}

// Called by the app once it has applied gesture `id`.
function ack(id) {
  pending = pending.filter(function (g) { return g.id !== id; });
}

// Called by the app every 10 s and right after connecting: (re)send unconfirmed gestures.
function ping() {
  appConnected = true;
  lastPing = getTime();
  pending.forEach(send);
  Bluetooth.println("PONG");
}

setWatch(function () {
  clicks++;
  if (clickTimer) clearTimeout(clickTimer);
  clickTimer = setTimeout(function () {
    clickTimer = undefined;
    var n = clicks;
    clicks = 0;
    gesture(n);
  }, CLICK_GAP_MS);
}, BTN, { edge: "rising", repeat: true, debounce: 30 });

// The app went quiet: drop the link so the Puck advertises again and the Mac can reconnect.
setInterval(function () {
  if (appConnected && getTime() - lastPing > SILENT_LINK_S) {
    appConnected = false;
    NRF.disconnect();
  }
}, 10000);

NRF.on("connect", function () { appConnected = false; });     // not the app until it pings
NRF.on("disconnect", function () { appConnected = false; });  // keep the mode: tracking goes on on the Mac
