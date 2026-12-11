//! Spectrum Tap — a CLAP plugin that meters Bitwig's master output for
//! the StreamDock N4's LED spectrum zone.
//!
//! Drop it on the master track: it passes the audio through untouched and
//! measures 16 log-spaced band levels (30 Hz - 16 kHz) of the signal
//! INSIDE Bitwig's audio engine, publishing them as one OSC message
//! (`/spectrum/levels`, 16 floats 0..1) over UDP to the bridge
//! (127.0.0.1:9000 — the bridge's default OSC listen port).
//!
//! Why a plugin and not a loopback capture: Bitwig renders through its
//! audio device (typically ASIO), which bypasses the Windows audio
//! engine — a WASAPI loopback outside Bitwig can never see it. The tap
//! lives where the audio lives, so it works with any audio device.
//!
//! The band math mirrors `app/spectrum.py` exactly: Hann window,
//! Parseval-normalised summed band power -> dBFS -> floor/ceil/gamma
//! mapping, fast-attack / slow-decay smoothing. Pure metering: stereo
//! in/out, zero latency, no parameters, no notes, no GUI.
//!
//! The audio thread never blocks on I/O: computed levels go into a
//! small queue; a sender thread drains it and does the UDP sends.

use clap_sys::entry::clap_plugin_entry;
use clap_sys::ext::audio_ports::{
    clap_audio_port_info, clap_plugin_audio_ports, CLAP_AUDIO_PORT_IS_MAIN,
    CLAP_EXT_AUDIO_PORTS, CLAP_PORT_STEREO,
};
use clap_sys::ext::latency::{clap_plugin_latency, CLAP_EXT_LATENCY};
use clap_sys::factory::plugin_factory::{
    clap_plugin_factory, CLAP_PLUGIN_FACTORY_ID,
};
use clap_sys::host::clap_host;
use clap_sys::id::CLAP_INVALID_ID;
use clap_sys::plugin::{clap_plugin, clap_plugin_descriptor};
use clap_sys::plugin_features::{
    CLAP_PLUGIN_FEATURE_AUDIO_EFFECT, CLAP_PLUGIN_FEATURE_STEREO,
};
use clap_sys::process::{clap_process, clap_process_status, CLAP_PROCESS_CONTINUE};
use clap_sys::version::{clap_version_is_compatible, CLAP_VERSION};

use rustfft::num_complex::Complex;
use rustfft::{Fft, FftPlanner};
use std::ffi::{c_char, c_void, CStr};
use std::net::UdpSocket;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::thread::JoinHandle;

// ---- analysis shape (mirrors app/spectrum.py) ---------------------------
const BAND_COUNT: usize = 16;
const FFT_SIZE: usize = 4096;
const HOP: usize = 4096; // one analysis per FFT window (~0.09 s at 44.1k)
const BAND_LOW_HZ: f64 = 30.0;
const BAND_HIGH_HZ: f64 = 16000.0;
const FLOOR_DB: f64 = -58.0;
const CEIL_DB: f64 = -10.0;
const GAMMA: f64 = 0.7;
const ATTACK: f64 = 0.55;
const DECAY: f64 = 0.16;
/// Hann window power gain (mean of w^2) — the Parseval normaliser.
const HANN_POWER_GAIN: f64 = 0.375;
/// sum(bin powers) * POWER_SCALE == time-domain-equivalent RMS^2.
const POWER_SCALE: f64 =
    2.0 / ((FFT_SIZE * FFT_SIZE) as f64 * HANN_POWER_GAIN);
/// The bridge's default OSC listen port.
const TARGET_ADDR: &str = "127.0.0.1:9000";

// ---- static descriptor strings ------------------------------------------
static PLUGIN_ID: &CStr = c"com.streamdock.spectrumtap";
static PLUGIN_NAME: &CStr = c"Spectrum Tap";
static PLUGIN_VENDOR: &CStr = c"StreamDock Bitwig Bridge";
static PLUGIN_URL: &CStr = c"https://github.com/13thHR/streamdock-bitwig";
static PLUGIN_VERSION_STR: &CStr = c"1.0.0";
static PLUGIN_DESCRIPTION: &CStr =
    c"Meters Bitwig's master output and feeds the StreamDock N4 LED spectrum.";
/// Raw pointers are not `Sync`, but statics must be — the standard
/// newtype wrapper for pointer arrays in statics.
#[repr(C)]
struct FeatureArray([*const c_char; 3]);
unsafe impl Sync for FeatureArray {}

static FEATURES: FeatureArray = FeatureArray([
    CLAP_PLUGIN_FEATURE_AUDIO_EFFECT.as_ptr(),
    CLAP_PLUGIN_FEATURE_STEREO.as_ptr(),
    std::ptr::null(),
]);

static DESCRIPTOR: clap_plugin_descriptor = clap_plugin_descriptor {
    clap_version: CLAP_VERSION,
    id: PLUGIN_ID.as_ptr(),
    name: PLUGIN_NAME.as_ptr(),
    vendor: PLUGIN_VENDOR.as_ptr(),
    url: PLUGIN_URL.as_ptr(),
    manual_url: std::ptr::null(),
    support_url: PLUGIN_URL.as_ptr(),
    version: PLUGIN_VERSION_STR.as_ptr(),
    description: PLUGIN_DESCRIPTION.as_ptr(),
    features: FEATURES.0.as_ptr(),
};

// ---- OSC encoding ---------------------------------------------------------

/// Encode one OSC 1.0 message: "/spectrum/levels" + 16 big-endian floats.
fn encode_osc_levels(levels: &[f32; BAND_COUNT]) -> Vec<u8> {
    let mut msg = Vec::with_capacity(104);
    msg.extend_from_slice(b"/spectrum/levels");
    msg.push(0);
    while msg.len() % 4 != 0 {
        msg.push(0);
    }
    msg.extend_from_slice(b",ffffffffffffffff"); // 16 floats
    msg.push(0);
    while msg.len() % 4 != 0 {
        msg.push(0);
    }
    for v in levels {
        msg.extend_from_slice(&v.to_be_bytes());
    }
    msg
}

// ---- sender thread (the audio thread never does I/O) ----------------------

struct Sender {
    queue: Arc<Mutex<Vec<[f32; BAND_COUNT]>>>,
    wake: Arc<Condvar>,
    shutdown: Arc<AtomicBool>,
    handle: Option<JoinHandle<()>>,
}

impl Sender {
    fn new() -> Option<Sender> {
        let socket = UdpSocket::bind("0.0.0.0:0").ok()?;
        let queue = Arc::new(Mutex::new(Vec::new()));
        let wake = Arc::new(Condvar::new());
        let shutdown = Arc::new(AtomicBool::new(false));
        let (tq, tw, ts) = (queue.clone(), wake.clone(), shutdown.clone());
        let handle = std::thread::Builder::new()
            .name("spectrum-tap-tx".into())
            .spawn(move || {
                let mut q = tq.lock().unwrap();
                while !ts.load(Ordering::Relaxed) {
                    if q.is_empty() {
                        q = tw.wait(q).unwrap();
                    }
                    let batch = std::mem::take(&mut *q);
                    drop(q);
                    for levels in batch {
                        let msg = encode_osc_levels(&levels);
                        let _ = socket.send_to(&msg, TARGET_ADDR);
                    }
                    q = tq.lock().unwrap();
                }
            })
            .ok()?;
        Some(Sender { queue, wake, shutdown, handle: Some(handle) })
    }

    /// Non-blocking-ish: one tiny lock at ~11 Hz from the audio thread.
    fn push(&self, levels: [f32; BAND_COUNT]) {
        if let Ok(mut q) = self.queue.lock() {
            q.push(levels);
            // The bridge may be down: never let the queue grow unboundedly.
            while q.len() > 8 {
                q.remove(0);
            }
        }
        self.wake.notify_one();
    }

    fn stop(&mut self) {
        self.shutdown.store(true, Ordering::Relaxed);
        self.wake.notify_one();
        if let Some(h) = self.handle.take() {
            let _ = h.join();
        }
    }
}

// ---- DSP core (testable without any CLAP machinery) ----------------------

struct Dsp {
    sr: f64,
    window: Vec<f64>,
    fft: Arc<dyn Fft<f32>>,
    scratch: Vec<Complex<f32>>,
    spec: Vec<Complex<f32>>,
    edges_bins: [usize; BAND_COUNT + 1],
    prev: [f32; BAND_COUNT],
}

impl Dsp {
    fn new(sr: f64) -> Dsp {
        let mut planner = FftPlanner::<f32>::new();
        let fft = planner.plan_fft_forward(FFT_SIZE);
        let window: Vec<f64> = (0..FFT_SIZE)
            .map(|i| {
                0.5 - 0.5
                    * (2.0 * std::f64::consts::PI * i as f64
                        / (FFT_SIZE - 1) as f64)
                        .cos()
            })
            .collect();
        let scratch_len = fft.get_inplace_scratch_len();
        let mut dsp = Dsp {
            sr,
            window,
            fft,
            scratch: vec![Complex::new(0.0, 0.0); scratch_len],
            spec: vec![Complex::new(0.0, 0.0); FFT_SIZE],
            edges_bins: [0; BAND_COUNT + 1],
            prev: [0.0; BAND_COUNT],
        };
        dsp.compute_edges();
        dsp
    }

    fn set_rate(&mut self, sr: f64) {
        if sr > 0.0 && sr != self.sr {
            self.sr = sr;
            self.compute_edges();
        }
    }

    /// Log-spaced band edges -> FFT bin indices (first bin at/above the
    /// edge, matching numpy's searchsorted on rfftfreq).
    fn compute_edges(&mut self) {
        let bins_per_hz = FFT_SIZE as f64 / self.sr;
        for i in 0..=BAND_COUNT {
            let edge = BAND_LOW_HZ
                * (BAND_HIGH_HZ / BAND_LOW_HZ).powf(i as f64 / BAND_COUNT as f64);
            let k = (edge * bins_per_hz).ceil() as usize;
            self.edges_bins[i] = k.min(FFT_SIZE / 2);
        }
    }

    /// Analyse `ring` (FFT_SIZE samples, oldest-first starting at `pos`)
    /// and return the smoothed 0..1 band levels.
    fn analyse_ring(&mut self, ring: &[f32], pos: usize) -> [f32; BAND_COUNT] {
        let n = ring.len().min(FFT_SIZE);
        for i in 0..n {
            let s = ring[(pos + i) % n];
            self.spec[i] =
                Complex::new((s as f64 * self.window[i]) as f32, 0.0);
        }
        let mut scratch = std::mem::take(&mut self.scratch);
        self.fft.process_with_scratch(&mut self.spec, &mut scratch);
        self.scratch = scratch;

        let mut raw = [0.0f64; BAND_COUNT];
        for i in 0..BAND_COUNT {
            let lo = self.edges_bins[i];
            let hi = self.edges_bins[i + 1].max(lo + 1).min(FFT_SIZE / 2 + 1);
            let mut power = 0.0f64;
            for k in lo..hi {
                let re = self.spec[k].re as f64;
                let im = self.spec[k].im as f64;
                power += re * re + im * im;
            }
            let rms = (power * POWER_SCALE).sqrt();
            let db = 20.0 * (rms + 1e-9).log10();
            let lvl = ((db - FLOOR_DB) / (CEIL_DB - FLOOR_DB)).clamp(0.0, 1.0);
            raw[i] = lvl.powf(GAMMA);
        }
        // Fast attack, slow decay — the classic meter feel.
        for i in 0..BAND_COUNT {
            let prev = self.prev[i] as f64;
            let rate = if raw[i] > prev { ATTACK } else { DECAY };
            self.prev[i] = (prev + (raw[i] - prev) * rate) as f32;
        }
        self.prev
    }
}

// ---- plugin instance ------------------------------------------------------

struct Plug {
    plugin: clap_plugin,
    host: *const clap_host,
    dsp: Dsp,
    ring: Vec<f32>,
    ring_pos: usize, // index of the OLDEST sample
    since_send: usize,
    mix: Vec<f64>,
    sender: Option<Sender>,
}

impl Plug {
    fn new(host: *const clap_host) -> Plug {
        let mut plug = Plug {
            plugin: clap_plugin {
                desc: &DESCRIPTOR as *const clap_plugin_descriptor,
                plugin_data: std::ptr::null_mut(),
                init: Some(plug_init),
                destroy: Some(plug_destroy),
                activate: Some(plug_activate),
                deactivate: Some(plug_deactivate),
                start_processing: Some(plug_start),
                stop_processing: Some(plug_stop),
                reset: Some(plug_reset),
                process: Some(plug_process),
                get_extension: Some(plug_get_extension),
                on_main_thread: Some(plug_on_main_thread),
            },
            host,
            dsp: Dsp::new(44100.0),
            ring: vec![0.0; FFT_SIZE],
            ring_pos: 0,
            since_send: 0,
            mix: vec![0.0; 1024],
            sender: Sender::new(),
        };
        // Point the plugin struct at itself (single heap allocation).
        plug.plugin.plugin_data = std::ptr::null_mut(); // set by the factory
        plug
    }
}

unsafe extern "C" fn plug_init(_plugin: *const clap_plugin) -> bool {
    true // all state is built at creation time
}

unsafe extern "C" fn plug_destroy(plugin: *const clap_plugin) {
    let ptr = (*plugin).plugin_data as *mut Plug;
    if !ptr.is_null() {
        let mut plug = Box::from_raw(ptr);
        if let Some(mut sender) = plug.sender.take() {
            sender.stop();
        }
        // plug drops here, freeing the allocation
    }
}

unsafe extern "C" fn plug_activate(
    plugin: *const clap_plugin,
    sample_rate: f64,
    _min_frames: u32,
    _max_frames: u32,
) -> bool {
    let plug = &mut *(*plugin).plugin_data.cast::<Plug>();
    plug.dsp.set_rate(sample_rate);
    true
}

unsafe extern "C" fn plug_deactivate(_plugin: *const clap_plugin) {}

unsafe extern "C" fn plug_start(_plugin: *const clap_plugin) -> bool {
    true
}

unsafe extern "C" fn plug_stop(_plugin: *const clap_plugin) {}

unsafe extern "C" fn plug_reset(plugin: *const clap_plugin) {
    let plug = &mut *(*plugin).plugin_data.cast::<Plug>();
    for v in plug.ring.iter_mut() {
        *v = 0.0;
    }
    plug.ring_pos = 0;
    plug.since_send = 0;
    for v in plug.dsp.prev.iter_mut() {
        *v = 0.0;
    }
}

unsafe extern "C" fn plug_process(
    plugin: *const clap_plugin,
    process: *const clap_process,
) -> clap_process_status {
    let plug = &mut *(*plugin).plugin_data.cast::<Plug>();
    let n = (*process).frames_count as usize;
    let in_count = (*process).audio_inputs_count as usize;
    let out_count = (*process).audio_outputs_count as usize;
    if n == 0
        || in_count == 0
        || out_count == 0
        || (*process).audio_inputs.is_null()
        || (*process).audio_outputs.is_null()
    {
        return CLAP_PROCESS_CONTINUE;
    }
    let ins = std::slice::from_raw_parts((*process).audio_inputs, in_count);
    let outs = std::slice::from_raw_parts_mut((*process).audio_outputs, out_count);
    let inb = &ins[0];
    let outb = &mut outs[0];
    let chans_in = inb.channel_count as usize;
    let chans_out = outb.channel_count as usize;
    let use64 = !inb.data64.is_null();
    if chans_in == 0 {
        return CLAP_PROCESS_CONTINUE;
    }

    // --- pass-through copy (the tap never alters the audio) ---
    let copy_chans = chans_in.min(chans_out);
    if use64 && !outb.data64.is_null() {
        for c in 0..copy_chans {
            let src = std::slice::from_raw_parts(*inb.data64.add(c), n);
            let dst = std::slice::from_raw_parts_mut(*outb.data64.add(c), n);
            dst.copy_from_slice(src);
        }
    } else if !inb.data32.is_null() && !outb.data32.is_null() {
        for c in 0..copy_chans {
            let src = std::slice::from_raw_parts(*inb.data32.add(c), n);
            let dst = std::slice::from_raw_parts_mut(*outb.data32.add(c), n);
            dst.copy_from_slice(src);
        }
    }

    // --- mono mix into the analysis ring ---
    if plug.mix.len() < n {
        plug.mix.resize(n, 0.0);
    }
    for v in plug.mix[..n].iter_mut() {
        *v = 0.0;
    }
    if use64 {
        for c in 0..chans_in {
            let src = std::slice::from_raw_parts(*inb.data64.add(c), n);
            for i in 0..n {
                plug.mix[i] += src[i];
            }
        }
    } else if !inb.data32.is_null() {
        for c in 0..chans_in {
            let src = std::slice::from_raw_parts(*inb.data32.add(c), n);
            for i in 0..n {
                plug.mix[i] += src[i] as f64;
            }
        }
    }
    let inv = 1.0 / chans_in as f64;
    for i in 0..n {
        plug.ring[plug.ring_pos] = (plug.mix[i] * inv) as f32;
        plug.ring_pos = (plug.ring_pos + 1) % FFT_SIZE;
    }

    // --- one analysis per window, queued for the sender thread ---
    plug.since_send += n;
    if plug.since_send >= HOP {
        plug.since_send -= HOP;
        let levels = plug.dsp.analyse_ring(&plug.ring, plug.ring_pos);
        if let Some(sender) = &plug.sender {
            sender.push(levels);
        }
    }
    CLAP_PROCESS_CONTINUE
}

unsafe extern "C" fn plug_get_extension(
    _plugin: *const clap_plugin,
    id: *const c_char,
) -> *const c_void {
    if id.is_null() {
        return std::ptr::null();
    }
    let id = CStr::from_ptr(id);
    if id == CLAP_EXT_LATENCY {
        return &LATENCY as *const clap_plugin_latency as *const c_void;
    }
    if id == CLAP_EXT_AUDIO_PORTS {
        return &AUDIO_PORTS as *const clap_plugin_audio_ports as *const c_void;
    }
    std::ptr::null()
}

unsafe extern "C" fn plug_on_main_thread(_plugin: *const clap_plugin) {}

// ---- audio ports: one stereo input, one stereo output ---------------------

unsafe extern "C" fn ports_count(_plugin: *const clap_plugin, _is_input: bool) -> u32 {
    1
}

unsafe extern "C" fn ports_get(
    _plugin: *const clap_plugin,
    index: u32,
    is_input: bool,
    info: *mut clap_audio_port_info,
) -> bool {
    if index > 0 || info.is_null() {
        return false;
    }
    let info = &mut *info;
    info.id = 0;
    info.flags = CLAP_AUDIO_PORT_IS_MAIN;
    info.channel_count = 2;
    info.port_type = CLAP_PORT_STEREO.as_ptr();
    info.in_place_pair = CLAP_INVALID_ID;
    let name: &[u8] = if is_input { b"Input" } else { b"Output" };
    for slot in info.name.iter_mut() {
        *slot = 0;
    }
    for (i, &byte) in name.iter().enumerate() {
        info.name[i] = byte as c_char;
    }
    true
}

static AUDIO_PORTS: clap_plugin_audio_ports = clap_plugin_audio_ports {
    count: Some(ports_count),
    get: Some(ports_get),
};

// ---- latency: the tap adds none -------------------------------------------

unsafe extern "C" fn latency_get(_plugin: *const clap_plugin) -> u32 {
    0
}

static LATENCY: clap_plugin_latency = clap_plugin_latency {
    get: Some(latency_get),
};

// ---- factory + entry -------------------------------------------------------

unsafe extern "C" fn factory_count(_factory: *const clap_plugin_factory) -> u32 {
    1
}

unsafe extern "C" fn factory_descriptor(
    _factory: *const clap_plugin_factory,
    index: u32,
) -> *const clap_plugin_descriptor {
    if index == 0 {
        &DESCRIPTOR as *const clap_plugin_descriptor
    } else {
        std::ptr::null()
    }
}

unsafe extern "C" fn factory_create(
    _factory: *const clap_plugin_factory,
    host: *const clap_host,
    plugin_id: *const c_char,
) -> *const clap_plugin {
    if host.is_null() || plugin_id.is_null() {
        return std::ptr::null();
    }
    if !clap_version_is_compatible((*host).clap_version) {
        return std::ptr::null();
    }
    if CStr::from_ptr(plugin_id) != PLUGIN_ID {
        return std::ptr::null();
    }
    let plug = Box::new(Plug::new(host));
    let ptr = Box::into_raw(plug);
    (*ptr).plugin.plugin_data = ptr.cast::<c_void>();
    std::ptr::addr_of!((*ptr).plugin)
}

static FACTORY: clap_plugin_factory = clap_plugin_factory {
    get_plugin_count: Some(factory_count),
    get_plugin_descriptor: Some(factory_descriptor),
    create_plugin: Some(factory_create),
};

unsafe extern "C" fn entry_init(_plugin_path: *const c_char) -> bool {
    true
}

unsafe extern "C" fn entry_deinit() {}

unsafe extern "C" fn entry_get_factory(
    factory_id: *const c_char,
) -> *const c_void {
    if factory_id.is_null() {
        return std::ptr::null();
    }
    if CStr::from_ptr(factory_id) == CLAP_PLUGIN_FACTORY_ID {
        return &FACTORY as *const clap_plugin_factory as *const c_void;
    }
    std::ptr::null()
}

/// The symbol the host resolves (see free-audio/clap's plugin template).
#[unsafe(no_mangle)]
pub static clap_entry: clap_plugin_entry = clap_plugin_entry {
    clap_version: CLAP_VERSION,
    init: Some(entry_init),
    deinit: Some(entry_deinit),
    get_factory: Some(entry_get_factory),
};

// ---- tests -----------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    fn sine(sr: f64, hz: f64, amp: f64, n: usize) -> Vec<f32> {
        (0..n)
            .map(|i| {
                (amp * (2.0 * std::f64::consts::PI * hz * i as f64 / sr).sin())
                    as f32
            })
            .collect()
    }

    #[test]
    fn hann_window_tapers_at_the_ends() {
        let dsp = Dsp::new(44100.0);
        assert!(dsp.window[0].abs() < 1e-9);
        assert!(dsp.window[FFT_SIZE - 1].abs() < 1e-9);
        assert!((dsp.window[FFT_SIZE / 2] - 1.0).abs() < 1e-3);
    }

    #[test]
    fn band_edges_are_log_spaced_and_in_range() {
        let dsp = Dsp::new(44100.0);
        // 30 Hz -> bin 1-ish, 16 kHz -> bin 1485-ish at 44.1k
        assert!(dsp.edges_bins[0] >= 1);
        assert!(dsp.edges_bins[BAND_COUNT] <= FFT_SIZE / 2);
        for i in 1..=BAND_COUNT {
            assert!(dsp.edges_bins[i] >= dsp.edges_bins[i - 1]);
        }
    }

    #[test]
    fn one_khz_tone_peaks_in_its_own_band() {
        // 1000 Hz sits in band 8 (edges 692.8 - 1025.8 Hz at this split).
        let mut dsp = Dsp::new(44100.0);
        let tone = sine(44100.0, 1000.0, 0.5, FFT_SIZE);
        let mut levels = dsp.prev;
        for _ in 0..12 {
            // repeated analyses let the attack ramp up
            levels = dsp.analyse_ring(&tone, 0);
        }
        let peak = (0..BAND_COUNT).max_by(|a, b| {
            levels[*a].partial_cmp(&levels[*b]).unwrap()
        })
        .unwrap();
        assert_eq!(peak, 8, "expected band 8, got {peak}: {levels:?}");
        assert!(levels[8] > 0.3, "tone band too weak: {levels:?}");
        assert!(levels[0] < 0.1, "bass band lit: {levels:?}");
    }

    #[test]
    fn silence_stays_dark() {
        let mut dsp = Dsp::new(44100.0);
        let quiet = vec![0.0f32; FFT_SIZE];
        for _ in 0..12 {
            dsp.analyse_ring(&quiet, 0);
        }
        assert!(dsp.prev.iter().all(|v| *v < 0.01));
    }

    #[test]
    fn quiet_tone_lights_only_its_band() {
        // Calibration regression (mirrors the Python engine's test):
        // a -20 dBFS tone must light its own band, not every band.
        let mut dsp = Dsp::new(44100.0);
        let tone = sine(44100.0, 1000.0, 0.1, FFT_SIZE);
        let mut levels = dsp.prev;
        for _ in 0..12 {
            levels = dsp.analyse_ring(&tone, 0);
        }
        assert!(levels[8] > 0.4 && levels[8] <= 1.0, "levels: {levels:?}");
        assert!(levels[0] < 0.1 && levels[BAND_COUNT - 1] < 0.1,
                "levels: {levels:?}");
    }

    #[test]
    fn osc_message_layout() {
        let levels = [0.0f32; BAND_COUNT];
        let msg = encode_osc_levels(&levels);
        assert_eq!(msg.len(), 104); // 20 addr + 20 tags + 64 floats
        assert_eq!(&msg[..17], b"/spectrum/levels\0");
        assert!(msg[17..20].iter().all(|b| *b == 0));
        assert_eq!(&msg[20..38], b",ffffffffffffffff\0");
        assert!(msg[38..40].iter().all(|b| *b == 0));
        // big-endian: 0.5 = 0x3f000000
        let half = [0.5f32; BAND_COUNT];
        let msg = encode_osc_levels(&half);
        assert_eq!(&msg[40..44], &[0x3f, 0x00, 0x00, 0x00]);
    }

    #[test]
    fn ring_rotation_reads_chronologically() {
        let mut dsp = Dsp::new(44100.0);
        // A ring whose oldest sample sits mid-array must still analyse the
        // most recent FFT_SIZE samples in order.
        let mut ring = vec![0.0f32; FFT_SIZE];
        let tone = sine(44100.0, 1000.0, 0.5, FFT_SIZE);
        let pos = 1000;
        for i in 0..FFT_SIZE {
            ring[(pos + i) % FFT_SIZE] = tone[i];
        }
        let mut levels = dsp.prev;
        for _ in 0..12 {
            levels = dsp.analyse_ring(&ring, pos);
        }
        assert!(levels[8] > 0.3, "rotated ring lost the tone: {levels:?}");
    }
}
