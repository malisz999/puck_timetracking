// Puck.js time register: button input and LED feedback.
//
// The Mac CLI keeps all the time-tracking state. This code only:
//   * groups quick presses into one gesture and sends "CLICK <n>" over BLE UART,
//   * shows the LED pattern the CLI asks for with setMode("work" | "break" | "stop" | "idle").
//
// Upload with the Espruino Web IDE to Flash so it survives a battery change.

var CLICK_GAP_MS = 400;     // presses closer together than this form one gesture
var BLINK_EVERY_MS = 5000;  // heartbeat interval in work / break mode
var BLINK_MS = 80;          // heartbeat flash length
var STOP_MS = 1000;         // long red flash when tracking stops

var clicks = 0;
var clickTimer;
var blinkTimer;
// Already connected when the code is (re)loaded over Bluetooth, so ask instead of assuming.
var connected = NRF.getSecurityStatus ? !!NRF.getSecurityStatus().connected : false;

function flash(led, ms) {
  led.set();
  setTimeout(function () { led.reset(); }, ms);
}

function setMode(mode) {
  if (blinkTimer) { clearInterval(blinkTimer); blinkTimer = undefined; }
  LED1.reset(); LED2.reset(); LED3.reset();

  if (mode === "work" || mode === "break") {
    var led = mode === "work" ? LED2 : LED1;  // green for work, red for break
    flash(led, BLINK_MS);
    blinkTimer = setInterval(function () { flash(led, BLINK_MS); }, BLINK_EVERY_MS);
  } else if (mode === "stop") {
    flash(LED1, STOP_MS);
  }
  // "idle": everything stays off
}

function sendGesture(n) {
  if (connected) {
    Bluetooth.println("CLICK " + n);
  } else {
    flash(LED3, 300);  // blue: the Mac app is not connected, the press went nowhere
  }
}

setWatch(function () {
  clicks++;
  if (clickTimer) clearTimeout(clickTimer);
  clickTimer = setTimeout(function () {
    clickTimer = undefined;
    var n = clicks;
    clicks = 0;
    sendGesture(n);
  }, CLICK_GAP_MS);
}, BTN, { edge: "rising", repeat: true, debounce: 30 });

NRF.on("connect", function () { connected = true; });
NRF.on("disconnect", function () {
  connected = false;
  setMode("idle");  // don't keep blinking a mode nobody is tracking
});
