// StreamDock N4 -> Bitwig feedback controller script.
//
// This is the "Bitwig side" of the bidirectional bridge. It does NOT handle the
// StreamDock's control messages (those go through a separate *Generic MIDI
// Keyboard* controller + MIDI Learn). Its only job is to observe Bitwig state
// and push it back to the StreamDock bridge app over a loopMIDI port so the
// deck's LCD keys can light up (transport) and show mixer state.
//
// Feedback protocol (sysex), matching app/bridge.py:
//     F0 7D <type> <payload...> F7
//       type 0x01  transport : [playing, recording, looping]   (0 / 127)
//       type 0x20  mixer     : [track, mute, solo, volume]     (volume 0-127)
//
// Install:
//   1. Copy the whole "StreamDock" folder into:
//        %USERPROFILE%\Documents\Bitwig Studio\Controller Scripts\
//   2. Bitwig -> Dashboard -> Settings -> Controllers -> Add ->
//      "StreamDock" -> "N4 Bridge Feedback".
//   3. Set the controller's MIDI *output* to your loopMIDI feedback port
//      (e.g. "Bitwig->SD"). The MIDI input can be left unassigned.
//
// NOTE: the Bitwig controller API differs slightly between versions. The
// transport observer below is standard; the mixer section is written
// defensively so that if a method is missing in your Bitwig build it is
// skipped instead of breaking transport feedback.

loadAPI(1);

host.defineController(
    "StreamDock",
    "N4 Bridge Feedback",
    "1.0",
    "d4e5f6a7-b8c9-4d0e-8f1a-2b3c4d5e6f70"
);
host.defineMidiPorts(1, 1);
host.addDeviceNameBasedDiscoveryPair(["StreamDock N4"], ["StreamDock N4"]);

var DEVICE_ID = 0x7d;
var FB_TRANSPORT = 0x01;
var FB_MIXER = 0x20;
var NUM_TRACKS = 8;

var midiOut;
var transport;
var trackBank;

var transportState = { playing: false, recording: false };

function init() {
    midiOut = host.getMidiOutPort(0);

    transport = host.createTransport();
    transport.addIsPlayingObserver(onPlayingChanged);
    if (typeof transport.addIsRecordingObserver === "function") {
        transport.addIsRecordingObserver(onRecordingChanged);
    }

    setupMixer();
}

// ---- transport ---------------------------------------------------------
function onPlayingChanged(playing) {
    transportState.playing = playing;
    sendTransport();
}

function onRecordingChanged(recording) {
    transportState.recording = recording;
    sendTransport();
}

function sendTransport() {
    sendSysexBytes([
        DEVICE_ID,
        FB_TRANSPORT,
        transportState.playing ? 127 : 0,
        transportState.recording ? 127 : 0,
        0, // looping — not exposed by this transport API version
    ]);
}

// ---- mixer (best effort) ----------------------------------------------
function setupMixer() {
    try {
        trackBank = host.createMainTrackBank(NUM_TRACKS, 0, 0);
        for (var i = 0; i < NUM_TRACKS; i++) {
            observeTrack(i);
        }
    } catch (e) {
        // Mixer feedback is optional; transport still works without it.
        host.println("StreamDock bridge: mixer setup skipped (" + e + ")");
    }
}

function observeTrack(index) {
    try {
        var track = trackBank.getItemAt(index);
        attachBoolObserver(track.getMute(), index);
        attachBoolObserver(track.getSolo(), index);
        attachValueObserver(track.getVolume(), index);
    } catch (e) {
        host.println("StreamDock bridge: track " + index + " skipped (" + e + ")");
    }
}

function attachBoolObserver(value, index) {
    try {
        value.addValueObserver(function () { sendMixer(index); });
    } catch (e) { /* ignore */ }
}

function attachValueObserver(value, index) {
    try {
        value.addValueObserver(function () { sendMixer(index); });
    } catch (e) { /* ignore */ }
}

function readBool(value) {
    try { return value.get() ? 127 : 0; } catch (e) { return 0; }
}

function readUnit(value) {
    try { return clamp(Math.round(value.get() * 127), 0, 127); }
    catch (e) { return 0; }
}

function sendMixer(index) {
    try {
        var track = trackBank.getItemAt(index);
        sendSysexBytes([
            DEVICE_ID,
            FB_MIXER,
            index,
            readBool(track.getMute()),
            readBool(track.getSolo()),
            readUnit(track.getVolume()),
        ]);
    } catch (e) { /* ignore */ }
}

// ---- sysex helper ------------------------------------------------------
function sendSysexBytes(payload) {
    var hex = "F0";
    for (var i = 0; i < payload.length; i++) {
        var b = payload[i] & 0x7f;
        hex += " " + pad2(b.toString(16));
    }
    hex += " F7";
    midiOut.sendSysex(hex);
}

function pad2(s) {
    return s.length < 2 ? "0" + s : s;
}

function clamp(v, lo, hi) {
    return Math.max(lo, Math.min(hi, v));
}

function flush() {
    // Feedback is emitted directly from the observers; nothing to batch.
}