//! Zero-dependency cross-platform (Linux + Windows) In-Process HTTP Worker Agent for Solver Cluster.
//!
//! Executes `finals_nest` directly in-process under a strict thread-budget semaphore, sharing:
//!   - In-RAM `RawInput` cache keyed by `input_hash` (zero temp files, zero disk I/O!)
//!   - Dataset-level `DatasetPrepared` cache holding pre-imported Jagua items + exact convex
//!     decompositions + shared lock-free `Arc<nfp45::Tables>` across ALL ratios & worker threads!
//!
//! Endpoints:
//!   GET  /health -> Live OS CPU%, free/total RAM, active_jobs, used_threads, max_threads
//!   POST /solve  -> Executes in-process `finals_nest` with warm shared NFP180 tables
//!   POST /cancel -> Cooperative per-`run_id` cancellation (never global!)
//!
//! Usage:
//!   finals-worker --host 0.0.0.0 --port 8765 --max-threads 14 [--name worker-1]

use finals_nest::model::{DatasetPrepared, LockedInput, MarkerTask, OrientMode, RawInput};
use finals_nest::{
    build_marker_nfp_if_worthwhile, effective_mode_for, init_solver_globals, solve_marker_task,
    SolveConfig,
};
use flate2::read::GzDecoder;
use flate2::write::GzEncoder;
use flate2::Compression;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{BTreeMap, HashMap};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{Shutdown, TcpListener, TcpStream};
use std::panic::AssertUnwindSafe;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

// ---------------------------------------------------------------------------
// Live OS CPU% & RAM Telemetry (Linux /proc + Windows kernel32, zero crates!)
// ---------------------------------------------------------------------------

#[derive(Clone, Copy, Default)]
struct SysStats {
    cpu_pct: f64,
    ram_free_mb: u64,
    ram_total_mb: u64,
}

#[cfg(target_os = "linux")]
fn read_linux_cpu_ticks() -> Option<(u64, u64)> {
    let txt = std::fs::read_to_string("/proc/stat").ok()?;
    let line = txt.lines().next()?;
    let nums: Vec<u64> = line
        .split_whitespace()
        .skip(1)
        .filter_map(|s| s.parse::<u64>().ok())
        .collect();
    if nums.len() < 4 {
        return None;
    }
    let idle = nums[3] + nums.get(4).copied().unwrap_or(0);
    let total: u64 = nums.iter().sum();
    Some((idle, total))
}

#[cfg(target_os = "linux")]
fn read_linux_ram_mb() -> (u64, u64) {
    let txt = match std::fs::read_to_string("/proc/meminfo") {
        Ok(t) => t,
        Err(_) => return (0, 0),
    };
    let mut avail_kb = 0u64;
    let mut free_kb = 0u64;
    let mut total_kb = 0u64;
    for line in txt.lines() {
        let mut parts = line.split_whitespace();
        let key = parts.next().unwrap_or("");
        let val = parts.next().and_then(|s| s.parse::<u64>().ok()).unwrap_or(0);
        match key {
            "MemAvailable:" => avail_kb = val,
            "MemFree:" => free_kb = val,
            "MemTotal:" => total_kb = val,
            _ => {}
        }
    }
    let free = if avail_kb > 0 { avail_kb } else { free_kb };
    (free / 1024, total_kb / 1024)
}

#[cfg(target_os = "windows")]
mod win_sys {
    #[repr(C)]
    #[derive(Clone, Copy, Default)]
    struct FileTime {
        low: u32,
        high: u32,
    }
    impl FileTime {
        fn as_u64(self) -> u64 {
            ((self.high as u64) << 32) | (self.low as u64)
        }
    }

    #[repr(C)]
    struct MemoryStatusEx {
        dw_length: u32,
        dw_memory_load: u32,
        ull_total_phys: u64,
        ull_avail_phys: u64,
        ull_total_page_file: u64,
        ull_avail_page_file: u64,
        ull_total_virtual: u64,
        ull_avail_virtual: u64,
        ull_avail_extended_virtual: u64,
    }

    #[repr(C)]
    struct ProcessPowerThrottlingState {
        version: u32,
        control_mask: u32,
        state_mask: u32,
    }

    pub const ABOVE_NORMAL_PRIORITY_CLASS: u32 = 0x0000_8000;

    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetSystemTimes(idle: *mut FileTime, kernel: *mut FileTime, user: *mut FileTime) -> i32;
        fn GlobalMemoryStatusEx(buf: *mut MemoryStatusEx) -> i32;
        fn GetCurrentProcess() -> *mut std::ffi::c_void;
        fn SetPriorityClass(h_process: *mut std::ffi::c_void, dw_priority_class: u32) -> i32;
        fn SetProcessInformation(
            h_process: *mut std::ffi::c_void,
            process_information_class: u32,
            process_information: *const std::ffi::c_void,
            process_information_size: u32,
        ) -> i32;
    }

    /// Disable Windows 11 EcoQoS / background E-core throttling (critical for Session-0 WMI
    /// workers on Intel 12th/13th/14th Gen hybrid P+E CPUs like MSI i5-12450H!) and raise
    /// process priority to ABOVE_NORMAL so Thread Director unlocks all P-cores + Turbo Boost.
    pub fn disable_eco_qos_and_boost() {
        unsafe {
            let h = GetCurrentProcess();
            let _ = SetPriorityClass(h, ABOVE_NORMAL_PRIORITY_CLASS);
            // ProcessPowerThrottling = 4, Version = 1, EXECUTION_SPEED = 1, StateMask = 0 (disable throttling)
            let state = ProcessPowerThrottlingState {
                version: 1,
                control_mask: 1,
                state_mask: 0,
            };
            let _ = SetProcessInformation(
                h,
                4,
                (&state as *const ProcessPowerThrottlingState).cast(),
                std::mem::size_of::<ProcessPowerThrottlingState>() as u32,
            );
        }
    }

    pub fn read_cpu_ticks() -> Option<(u64, u64)> {
        let mut idle = FileTime::default();
        let mut kernel = FileTime::default();
        let mut user = FileTime::default();
        let ok = unsafe { GetSystemTimes(&mut idle, &mut kernel, &mut user) };
        if ok == 0 {
            return None;
        }
        // In Windows GetSystemTimes, `kernel` includes `idle`.
        let total = kernel.as_u64().saturating_add(user.as_u64());
        Some((idle.as_u64(), total))
    }

    pub fn read_ram_mb() -> (u64, u64) {
        let mut st = MemoryStatusEx {
            dw_length: std::mem::size_of::<MemoryStatusEx>() as u32,
            dw_memory_load: 0,
            ull_total_phys: 0,
            ull_avail_phys: 0,
            ull_total_page_file: 0,
            ull_avail_page_file: 0,
            ull_total_virtual: 0,
            ull_avail_virtual: 0,
            ull_avail_extended_virtual: 0,
        };
        let ok = unsafe { GlobalMemoryStatusEx(&mut st) };
        if ok == 0 {
            return (0, 0);
        }
        (st.ull_avail_phys / (1024 * 1024), st.ull_total_phys / (1024 * 1024))
    }
}

fn sample_cpu_ticks() -> Option<(u64, u64)> {
    #[cfg(target_os = "linux")]
    {
        return read_linux_cpu_ticks();
    }
    #[cfg(target_os = "windows")]
    {
        return win_sys::read_cpu_ticks();
    }
    #[cfg(not(any(target_os = "linux", target_os = "windows")))]
    {
        None
    }
}

fn sample_ram_mb() -> (u64, u64) {
    #[cfg(target_os = "linux")]
    {
        return read_linux_ram_mb();
    }
    #[cfg(target_os = "windows")]
    {
        return win_sys::read_ram_mb();
    }
    #[cfg(not(any(target_os = "linux", target_os = "windows")))]
    {
        (0, 0)
    }
}

fn get_hostname() -> String {
    if let Ok(h) = std::env::var("COMPUTERNAME") {
        if !h.trim().is_empty() {
            return h.trim().to_string();
        }
    }
    if let Ok(h) = std::env::var("HOSTNAME") {
        if !h.trim().is_empty() {
            return h.trim().to_string();
        }
    }
    #[cfg(target_os = "linux")]
    if let Ok(h) = std::fs::read_to_string("/etc/hostname") {
        if !h.trim().is_empty() {
            return h.trim().to_string();
        }
    }
    "unknown-worker".to_string()
}

// ---------------------------------------------------------------------------
// Thread-Budget Semaphore + RAII Guards
// ---------------------------------------------------------------------------

struct ThreadBudget {
    max_threads: usize,
    state: Mutex<(usize, usize)>, // (used_threads, active_jobs)
    cv: Condvar,
}

#[derive(Debug, PartialEq, Eq)]
enum AcquireError {
    Cancelled,
    Timeout(String),
}

impl ThreadBudget {
    fn new(max_threads: usize) -> Self {
        Self {
            max_threads: max_threads.max(1),
            state: Mutex::new((0, 0)),
            cv: Condvar::new(),
        }
    }

    fn acquire(
        self: &Arc<Self>,
        want: usize,
        timeout: Duration,
        cancel: Option<&AtomicBool>,
    ) -> Result<BudgetGuard, AcquireError> {
        let need = want.clamp(1, self.max_threads);
        let deadline = Instant::now() + timeout;
        let mut guard = self
            .state
            .lock()
            .map_err(|_| AcquireError::Timeout("budget lock poisoned".to_string()))?;
        loop {
            if cancel.is_some_and(|c| c.load(Ordering::Acquire)) {
                return Err(AcquireError::Cancelled);
            }
            if guard.0 == 0 || guard.0 + need <= self.max_threads {
                guard.0 += need;
                guard.1 += 1;
                return Ok(BudgetGuard {
                    budget: Arc::clone(self),
                    held: need,
                });
            }
            let now = Instant::now();
            if now >= deadline {
                return Err(AcquireError::Timeout(
                    "worker thread budget saturated (timeout)".to_string(),
                ));
            }
            let wait_slice = (deadline - now).min(Duration::from_millis(50));
            let (g, _) = self
                .cv
                .wait_timeout(guard, wait_slice)
                .map_err(|_| AcquireError::Timeout("budget condvar poisoned".to_string()))?;
            guard = g;
        }
    }

    fn notify_all(&self) {
        if let Ok(_g) = self.state.lock() {
            self.cv.notify_all();
        }
    }

    fn snapshot(&self) -> (usize, usize) {
        self.state.lock().map(|g| *g).unwrap_or((0, 0))
    }
}

// ---------------------------------------------------------------------------
// Strict Per-`run_id` Cooperative Cancel Registry (NEVER global!)
// ---------------------------------------------------------------------------

const CANCEL_ENTRY_TTL: Duration = Duration::from_secs(180);

struct RunCancelEntry {
    flag: Arc<AtomicBool>,
    active_jobs: usize,
    last_touched: Instant,
}

struct RunCancelRegistry {
    entries: Mutex<HashMap<String, RunCancelEntry>>,
}

struct RunJobGuard {
    registry: Arc<RunCancelRegistry>,
    run_id: String,
}

impl Drop for RunJobGuard {
    fn drop(&mut self) {
        if let Ok(mut map) = self.registry.entries.lock() {
            let now = Instant::now();
            let remove = if let Some(entry) = map.get_mut(&self.run_id) {
                entry.active_jobs = entry.active_jobs.saturating_sub(1);
                entry.last_touched = now;
                // Keep cancelled run_ids around for TTL so late-arriving /solve rejects cleanly;
                // remove normal finished run_ids immediately when active_jobs drops to 0.
                entry.active_jobs == 0 && !entry.flag.load(Ordering::Acquire)
            } else {
                false
            };
            if remove {
                map.remove(&self.run_id);
            }
        }
    }
}

impl RunCancelRegistry {
    fn new() -> Self {
        Self {
            entries: Mutex::new(HashMap::new()),
        }
    }

    fn prune_locked(map: &mut HashMap<String, RunCancelEntry>, now: Instant) {
        map.retain(|_, e| e.active_jobs > 0 || now.saturating_duration_since(e.last_touched) < CANCEL_ENTRY_TTL);
    }

    fn register_job(self: &Arc<Self>, run_id: &str) -> (Arc<AtomicBool>, RunJobGuard) {
        let now = Instant::now();
        let flag = if let Ok(mut map) = self.entries.lock() {
            Self::prune_locked(&mut map, now);
            let entry = map
                .entry(run_id.to_string())
                .or_insert_with(|| RunCancelEntry {
                    flag: Arc::new(AtomicBool::new(false)),
                    active_jobs: 0,
                    last_touched: now,
                });
            entry.active_jobs += 1;
            entry.last_touched = now;
            Arc::clone(&entry.flag)
        } else {
            Arc::new(AtomicBool::new(false))
        };
        (
            flag,
            RunJobGuard {
                registry: Arc::clone(self),
                run_id: run_id.to_string(),
            },
        )
    }

    fn cancel_run(&self, run_id: &str) -> usize {
        let now = Instant::now();
        if let Ok(mut map) = self.entries.lock() {
            Self::prune_locked(&mut map, now);
            let entry = map
                .entry(run_id.to_string())
                .or_insert_with(|| RunCancelEntry {
                    flag: Arc::new(AtomicBool::new(true)),
                    active_jobs: 0,
                    last_touched: now,
                });
            entry.flag.store(true, Ordering::Release);
            entry.last_touched = now;
            entry.active_jobs
        } else {
            0
        }
    }
}

struct BudgetGuard {
    budget: Arc<ThreadBudget>,
    held: usize,
}

impl Drop for BudgetGuard {
    fn drop(&mut self) {
        if let Ok(mut g) = self.budget.state.lock() {
            g.0 = g.0.saturating_sub(self.held);
            g.1 = g.1.saturating_sub(1);
            self.budget.cv.notify_all();
        }
    }
}

// ---------------------------------------------------------------------------
// Bounded In-RAM Dataset & NFP Cache (Zero Disk I/O, Thundering-Herd Safe!)
// ---------------------------------------------------------------------------

const MAX_RAW_INPUT_CACHE: usize = 16;
const MAX_PREPARED_CACHE: usize = 4;

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
struct PreparedKey {
    input_hash: String,
    mode: u8,
    gap_ten_thous: u64,
    angles_key: String,
}

struct PreparedSlot {
    last_used: AtomicU64,
    init: Mutex<Option<Arc<DatasetPrepared>>>,
}

fn mode_tag(mode: OrientMode) -> u8 {
    match mode {
        OrientMode::AllOneWay => 0,
        OrientMode::SetOneWay => 1,
        OrientMode::Free180 => 2,
    }
}

fn fnv1a_128_hex(bytes: &[u8]) -> String {
    let mut h1: u64 = 0xcbf29ce484222325;
    let mut h2: u64 = 0xaf63dc4c8601ec8c;
    for (i, &b) in bytes.iter().enumerate() {
        h1 ^= b as u64;
        h1 = h1.wrapping_mul(0x100000001b3);
        h2 ^= (b as u64).wrapping_add((i as u64).wrapping_mul(31));
        h2 = h2.wrapping_mul(0x100000001b3);
    }
    format!("auto_{h1:016x}{h2:016x}")
}

// ---------------------------------------------------------------------------
// Worker State & Request/Response Payloads
// ---------------------------------------------------------------------------

struct WorkerState {
    host: String,
    os: &'static str,
    cpus: usize,
    max_threads: usize,
    budget: Arc<ThreadBudget>,
    cancels: Arc<RunCancelRegistry>,
    stats: Mutex<SysStats>,
    raw_inputs: Mutex<HashMap<String, (u64, Arc<RawInput>)>>,
    prepared_cache: Mutex<HashMap<PreparedKey, Arc<PreparedSlot>>>,
    completed_jobs: AtomicU64,
    failed_jobs: AtomicU64,
    req_seq: AtomicU64,
    started_at: Instant,
}

#[derive(Serialize)]
struct HealthResponse {
    ok: bool,
    host: String,
    os: &'static str,
    cpus: usize,
    max_threads: usize,
    slots: usize,
    threads_per_slot: usize,
    used_threads: usize,
    active_jobs: usize,
    cpu_pct: f64,
    ram_free_mb: u64,
    ram_total_mb: u64,
    bin: bool,
    completed_jobs: u64,
    failed_jobs: u64,
    uptime_sec: u64,
}

#[derive(Deserialize)]
struct SolveRequest {
    #[serde(default)]
    input: Option<Value>,
    #[serde(default)]
    input_hash: Option<String>,
    ratio: BTreeMap<String, usize>,
    #[serde(default = "default_mode")]
    mode: String,
    #[serde(default = "default_time")]
    time_sec: f64,
    #[serde(default = "default_threads")]
    threads: usize,
    #[serde(default = "default_seed")]
    seed: u64,
    #[serde(default)]
    piece_angles: Option<Value>,
    #[serde(default)]
    locked: Option<Value>,
    #[serde(default)]
    stitch_blocks: Option<Vec<Value>>,
    #[serde(default)]
    stale_sec: Option<f64>,
    #[serde(default)]
    profile: Option<String>,
    #[serde(default)]
    symmetry: Option<String>,
    #[serde(default)]
    min_gap_mm: Option<f64>,
    #[serde(default)]
    warm_step: Option<f64>,
    #[serde(default)]
    run_id: Option<String>,
}

#[derive(Deserialize)]
struct CancelRequest {
    run_id: String,
}

fn default_mode() -> String {
    "free_180".to_string()
}
fn default_time() -> f64 {
    5.0
}
fn default_threads() -> usize {
    1
}
fn default_seed() -> u64 {
    1
}

// ---------------------------------------------------------------------------
// In-Process Solve Execution with Shared DatasetPrepared & NFP180 Cache
// ---------------------------------------------------------------------------

enum SolveError {
    CacheMiss(String),
    Cancelled(String),
    Failed(String),
}

fn sanitize_hash(h: &str) -> String {
    h.chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == '_' || *c == '-')
        .take(64)
        .collect()
}

fn resolve_raw_input(
    state: &Arc<WorkerState>,
    req: &SolveRequest,
    seq: u64,
) -> Result<(String, Arc<RawInput>), SolveError> {
    if let Some(raw_h) = &req.input_hash {
        let h = sanitize_hash(raw_h);
        if !h.is_empty() {
            if let Ok(mut cache) = state.raw_inputs.lock() {
                if let Some((last_used, arc_raw)) = cache.get_mut(&h) {
                    *last_used = seq;
                    return Ok((h, Arc::clone(arc_raw)));
                }
            }
            if let Some(inp) = &req.input {
                let parsed: RawInput = serde_json::from_value(inp.clone())
                    .map_err(|e| SolveError::Failed(format!("invalid input payload: {e}")))?;
                let arc_raw = Arc::new(parsed);
                if let Ok(mut cache) = state.raw_inputs.lock() {
                    if cache.len() >= MAX_RAW_INPUT_CACHE && !cache.contains_key(&h) {
                        if let Some(oldest_k) = cache
                            .iter()
                            .min_by_key(|(_, (ts, _))| *ts)
                            .map(|(k, _)| k.clone())
                        {
                            cache.remove(&oldest_k);
                        }
                    }
                    cache.insert(h.clone(), (seq, Arc::clone(&arc_raw)));
                }
                return Ok((h, arc_raw));
            }
            return Err(SolveError::CacheMiss(h));
        }
    }

    let inp = req
        .input
        .as_ref()
        .ok_or_else(|| SolveError::Failed("missing 'input' and 'input_hash'".to_string()))?;
    let bytes = serde_json::to_vec(inp)
        .map_err(|e| SolveError::Failed(format!("serialize input: {e}")))?;
    let h = fnv1a_128_hex(&bytes);
    if let Ok(mut cache) = state.raw_inputs.lock() {
        if let Some((last_used, arc_raw)) = cache.get_mut(&h) {
            *last_used = seq;
            return Ok((h, Arc::clone(arc_raw)));
        }
    }
    let parsed: RawInput = serde_json::from_slice(&bytes)
        .map_err(|e| SolveError::Failed(format!("invalid input payload: {e}")))?;
    let arc_raw = Arc::new(parsed);
    if let Ok(mut cache) = state.raw_inputs.lock() {
        if cache.len() >= MAX_RAW_INPUT_CACHE && !cache.contains_key(&h) {
            if let Some(oldest_k) = cache
                .iter()
                .min_by_key(|(_, (ts, _))| *ts)
                .map(|(k, _)| k.clone())
            {
                cache.remove(&oldest_k);
            }
        }
        cache.insert(h.clone(), (seq, Arc::clone(&arc_raw)));
    }
    Ok((h, arc_raw))
}

fn get_or_build_prepared(
    state: &Arc<WorkerState>,
    key: &PreparedKey,
    raw: &RawInput,
    mode: OrientMode,
    piece_angles: &HashMap<String, i32>,
    min_gap_mm: f64,
    seq: u64,
) -> Result<Arc<DatasetPrepared>, String> {
    let slot = {
        let mut cache = state
            .prepared_cache
            .lock()
            .map_err(|_| "prepared_cache lock poisoned".to_string())?;
        if let Some(existing) = cache.get(key) {
            existing.last_used.store(seq, Ordering::Relaxed);
            Arc::clone(existing)
        } else {
            if cache.len() >= MAX_PREPARED_CACHE {
                if let Some(oldest_k) = cache
                    .iter()
                    .min_by_key(|(_, s)| s.last_used.load(Ordering::Relaxed))
                    .map(|(k, _)| k.clone())
                {
                    cache.remove(&oldest_k);
                }
            }
            let s = Arc::new(PreparedSlot {
                last_used: AtomicU64::new(seq),
                init: Mutex::new(None),
            });
            cache.insert(key.clone(), Arc::clone(&s));
            s
        }
    };

    let mut init_guard = slot
        .init
        .lock()
        .map_err(|_| "prepared slot lock poisoned".to_string())?;
    if let Some(prep) = init_guard.as_ref() {
        return Ok(Arc::clone(prep));
    }

    match DatasetPrepared::build(raw, mode, piece_angles, min_gap_mm) {
        Ok(prep) => {
            let arc = Arc::new(prep);
            *init_guard = Some(Arc::clone(&arc));
            Ok(arc)
        }
        Err(e) => {
            drop(init_guard);
            if let Ok(mut cache) = state.prepared_cache.lock() {
                cache.remove(key);
            }
            Err(format!("DatasetPrepared::build failed: {e}"))
        }
    }
}

fn execute_solve(state: &Arc<WorkerState>, body: &[u8]) -> Result<Value, SolveError> {
    let req: SolveRequest = serde_json::from_slice(body)
        .map_err(|e| SolveError::Failed(format!("invalid JSON request: {e}")))?;

    let seq = state.req_seq.fetch_add(1, Ordering::Relaxed) + 1;

    // Bind strictly to this request's `run_id` cancel flag (if supplied) BEFORE acquiring budget
    let cancel_binding: Option<(Arc<AtomicBool>, RunJobGuard)> = req
        .run_id
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(|rid| state.cancels.register_job(rid));
    let cancel_ref: Option<&AtomicBool> = cancel_binding.as_ref().map(|(f, _)| f.as_ref());
    if cancel_ref.is_some_and(|c| c.load(Ordering::Acquire)) {
        return Err(SolveError::Cancelled("run cancelled before start".to_string()));
    }

    // Check/populate in-RAM input_hash cache BEFORE acquiring thread permit so a cache miss returns 409 immediately!
    let (inp_key, raw) = resolve_raw_input(state, &req, seq)?;

    let requested_mode = OrientMode::parse(&req.mode)
        .map_err(|e| SolveError::Failed(format!("invalid mode: {e}")))?;

    let piece_angles: HashMap<String, i32> = match &req.piece_angles {
        Some(v) if !v.is_null() => serde_json::from_value(v.clone())
            .map_err(|e| SolveError::Failed(format!("invalid piece_angles: {e}")))?,
        _ => HashMap::new(),
    };

    let locked_in: Vec<LockedInput> = match &req.locked {
        Some(v) if !v.is_null() => serde_json::from_value(v.clone())
            .map_err(|e| SolveError::Failed(format!("invalid locked: {e}")))?,
        _ => vec![],
    };

    let mut stitch_in: Vec<Vec<LockedInput>> = vec![];
    if let Some(sbs) = &req.stitch_blocks {
        for (bi, pls) in sbs.iter().enumerate() {
            let block: Vec<LockedInput> = if let Some(inner) = pls.get("placements") {
                serde_json::from_value(inner.clone())
            } else {
                serde_json::from_value(pls.clone())
            }
            .map_err(|e| SolveError::Failed(format!("invalid stitch block {bi}: {e}")))?;
            if !block.is_empty() {
                stitch_in.push(block);
            }
        }
    }

    let profile = req
        .profile
        .as_deref()
        .filter(|s| !s.is_empty())
        .unwrap_or("auto");
    let symmetry = req
        .symmetry
        .as_deref()
        .filter(|s| !s.is_empty())
        .unwrap_or("off");
    let min_gap_mm = req
        .min_gap_mm
        .filter(|g| g.is_finite() && *g > 0.0)
        .unwrap_or(0.0);
    let warm_step = req
        .warm_step
        .filter(|w| w.is_finite() && *w > 0.0 && *w < 0.2)
        .unwrap_or(0.008) as f32;
    let time_sec = req.time_sec.max(0.1) as f32;
    let stale_sec = req
        .stale_sec
        .filter(|s| s.is_finite() && *s > 0.0)
        .map(|s| s as f32);

    let (effective_mode, use_coherent_set) = effective_mode_for(
        requested_mode,
        profile,
        &req.ratio,
        &piece_angles,
        !locked_in.is_empty(),
        !stitch_in.is_empty(),
    );

    let req_threads = req.threads.clamp(1, state.max_threads);
    let _permit = state
        .budget
        .acquire(req_threads, Duration::from_secs(90), cancel_ref)
        .map_err(|e| match e {
            AcquireError::Cancelled => SolveError::Cancelled("cancelled while waiting for slot".to_string()),
            AcquireError::Timeout(msg) => SolveError::Failed(msg),
        })?;

    if cancel_ref.is_some_and(|c| c.load(Ordering::Acquire)) {
        return Err(SolveError::Cancelled("cancelled after slot acquire".to_string()));
    }

    let t_exec = Instant::now();
    let angles_key = if effective_mode == OrientMode::Free180 && !piece_angles.is_empty() {
        let sorted: BTreeMap<&String, &i32> = piece_angles.iter().collect();
        serde_json::to_string(&sorted).unwrap_or_default()
    } else {
        String::new()
    };
    let prep_key = PreparedKey {
        input_hash: inp_key,
        mode: mode_tag(effective_mode),
        gap_ten_thous: (min_gap_mm * 10000.0).round() as u64,
        angles_key,
    };

    let solve_res = std::panic::catch_unwind(AssertUnwindSafe(|| -> Result<Value, String> {
        let prep = get_or_build_prepared(
            state,
            &prep_key,
            &raw,
            effective_mode,
            &piece_angles,
            min_gap_mm,
            seq,
        )?;

        let (task, shared_tab) = if prep.nfp_tab.is_some() {
            let t = MarkerTask::from_prepared(&prep, &req.ratio, &locked_in)
                .map_err(|e| format!("from_prepared failed: {e}"))?;
            (t, prep.nfp_tab.clone())
        } else {
            // Rare dataset with > 256 buckets: fall back to per-marker build so active-size subset gets NFP!
            let t = MarkerTask::build(
                &raw,
                &req.ratio,
                effective_mode,
                &piece_angles,
                &locked_in,
                min_gap_mm,
            )
            .map_err(|e| format!("MarkerTask::build failed: {e}"))?;
            let tab = build_marker_nfp_if_worthwhile(&t, time_sec, req_threads);
            (t, tab)
        };

        let stitch_blocks = if !stitch_in.is_empty() && locked_in.is_empty() {
            Some(
                task.parse_stitch_blocks_from_values(&stitch_in)
                    .map_err(|e| format!("parse stitch blocks: {e}"))?,
            )
        } else {
            None
        };

        let spreads = [1usize];
        let cfg = SolveConfig {
            requested_mode,
            effective_mode,
            use_coherent_set,
            time_sec,
            stale_sec,
            threads: req_threads,
            seed: req.seed,
            profile,
            symmetry,
            warm_step,
            allow_stitch_flip: piece_angles.is_empty(),
            marker_id: 1,
            spreads: &spreads,
            cancel: cancel_ref,
        };

        let sol = solve_marker_task(&task, stitch_blocks.as_deref(), &cfg, shared_tab.as_ref())
            .map_err(|e| format!("solve failed: {e}"))?;
        let sec = (t_exec.elapsed().as_secs_f64() * 1000.0).round() / 1000.0;

        let mut resp = serde_json::json!({
            "placements": sol.out_json.get("placements").cloned().unwrap_or(Value::Array(vec![])),
            "length_mm": sol.telemetry.length_mm,
            "util_pct": sol.telemetry.util_pct,
            "piece_area_mm2": sol.telemetry.piece_area_mm2,
            "sparrow_len_mm": sol.telemetry.sparrow_len_mm,
            "squeezed_mm": sol.telemetry.squeezed_mm,
            "max_viol_mm": sol.telemetry.max_viol_mm,
            "sec": sec,
            "host": state.host,
        });
        if let Some(sym_pls) = sol.sym_placements {
            resp["sym_placements"] = sym_pls;
        }
        Ok(resp)
    }));

    match solve_res {
        Ok(Ok(val)) => Ok(val),
        Ok(Err(msg)) => {
            if cancel_ref.is_some_and(|c| c.load(Ordering::Acquire)) || msg.contains("cancelled") {
                Err(SolveError::Cancelled("cancelled".to_string()))
            } else {
                Err(SolveError::Failed(msg))
            }
        }
        Err(_) => Err(SolveError::Failed("in-process solver panicked".to_string())),
    }
}

// ---------------------------------------------------------------------------
// Minimal Robust HTTP/1.1 Keep-Alive + Gzip Connection Handler
// ---------------------------------------------------------------------------

fn write_http_json(
    stream: &mut TcpStream,
    code: u16,
    reason: &str,
    payload: &Value,
    accept_gzip: bool,
    keep_alive: bool,
) -> bool {
    let raw = serde_json::to_vec(payload).unwrap_or_else(|_| b"{}".to_vec());
    let (body, is_gz) = if accept_gzip && raw.len() > 512 {
        let mut enc = GzEncoder::new(Vec::with_capacity(raw.len() / 4), Compression::fast());
        if enc.write_all(&raw).is_ok() {
            if let Ok(gz) = enc.finish() {
                (gz, true)
            } else {
                (raw, false)
            }
        } else {
            (raw, false)
        }
    } else {
        (raw, false)
    };
    let conn_hdr = if keep_alive { "keep-alive" } else { "close" };
    let enc_hdr = if is_gz { "Content-Encoding: gzip\r\n" } else { "" };
    let header = format!(
        "HTTP/1.1 {code} {reason}\r\nContent-Type: application/json\r\n{enc_hdr}Content-Length: {}\r\nConnection: {conn_hdr}\r\n\r\n",
        body.len()
    );
    let ok = stream.write_all(header.as_bytes()).is_ok()
        && stream.write_all(&body).is_ok()
        && stream.flush().is_ok();
    if !keep_alive || !ok {
        // Graceful TCP FIN on Windows Winsock2 (prevents RST / Errno 104 over high-RTT relays!)
        let _ = stream.shutdown(Shutdown::Write);
    }
    ok && keep_alive
}

fn handle_client(mut stream: TcpStream, state: Arc<WorkerState>) {
    let _ = stream.set_nodelay(true);
    let _ = stream.set_write_timeout(Some(Duration::from_secs(120)));

    let mut reader = BufReader::new(match stream.try_clone() {
        Ok(s) => s,
        Err(_) => return,
    });

    // Support HTTP/1.1 Keep-Alive so high-RTT Tailscale DERP relays reuse warm TCP connections!
    loop {
        let _ = stream.set_read_timeout(Some(Duration::from_secs(65)));
        let mut req_line = String::new();
        match reader.read_line(&mut req_line) {
            Ok(0) | Err(_) => return,
            Ok(_) => {}
        }
        let mut parts = req_line.split_whitespace();
        let method = parts.next().unwrap_or("").to_string();
        let raw_path = parts.next().unwrap_or("").to_string();
        let version = parts.next().unwrap_or("HTTP/1.1").to_string();
        let path = raw_path.split('?').next().unwrap_or(&raw_path).to_string();

        let mut content_len: usize = 0;
        let mut expect_continue = false;
        let mut req_gzip = false;
        let mut accept_gzip = false;
        let mut keep_alive = version.eq_ignore_ascii_case("HTTP/1.1");

        loop {
            let mut line = String::new();
            match reader.read_line(&mut line) {
                Ok(0) | Err(_) => return,
                Ok(_) => {
                    let trimmed = line.trim();
                    if trimmed.is_empty() {
                        break;
                    }
                    if let Some((k, v)) = trimmed.split_once(':') {
                        let kl = k.trim().to_ascii_lowercase();
                        let vl = v.trim().to_ascii_lowercase();
                        if kl == "content-length" {
                            content_len = vl.parse::<usize>().unwrap_or(0);
                        } else if kl == "expect" && vl.contains("100-continue") {
                            expect_continue = true;
                        } else if kl == "content-encoding" && vl.contains("gzip") {
                            req_gzip = true;
                        } else if kl == "accept-encoding" && vl.contains("gzip") {
                            accept_gzip = true;
                        } else if kl == "connection" {
                            if vl.contains("close") {
                                keep_alive = false;
                            } else if vl.contains("keep-alive") {
                                keep_alive = true;
                            }
                        }
                    }
                }
            }
        }

        if expect_continue {
            if stream.write_all(b"HTTP/1.1 100 Continue\r\n\r\n").is_err() || stream.flush().is_err() {
                return;
            }
        }

        if method == "GET" && path == "/health" {
            let (used_threads, active_jobs) = state.budget.snapshot();
            let st = state.stats.lock().map(|g| *g).unwrap_or_default();
            let resp = HealthResponse {
                ok: true,
                host: state.host.clone(),
                os: state.os,
                cpus: state.cpus,
                max_threads: state.max_threads,
                slots: state.max_threads,
                threads_per_slot: 1,
                used_threads,
                active_jobs,
                cpu_pct: (st.cpu_pct * 10.0).round() / 10.0,
                ram_free_mb: st.ram_free_mb,
                ram_total_mb: st.ram_total_mb,
                bin: true,
                completed_jobs: state.completed_jobs.load(Ordering::Relaxed),
                failed_jobs: state.failed_jobs.load(Ordering::Relaxed),
                uptime_sec: state.started_at.elapsed().as_secs(),
            };
            let stay = match serde_json::to_value(&resp) {
                Ok(val) => write_http_json(&mut stream, 200, "OK", &val, accept_gzip, keep_alive),
                Err(_) => false,
            };
            if !stay {
                return;
            }
            continue;
        }

        if method == "POST" && path == "/cancel" {
            if content_len > 64 * 1024 {
                write_http_json(
                    &mut stream,
                    413,
                    "Payload Too Large",
                    &serde_json::json!({"error": "payload too large"}),
                    false,
                    false,
                );
                return;
            }
            let mut raw_body = vec![0u8; content_len];
            if content_len > 0 {
                if let Err(e) = reader.read_exact(&mut raw_body) {
                    write_http_json(
                        &mut stream,
                        400,
                        "Bad Request",
                        &serde_json::json!({"error": format!("read body: {e}")}),
                        false,
                        false,
                    );
                    return;
                }
            }
            let body = if req_gzip {
                let mut dec = GzDecoder::new(&raw_body[..]);
                let mut out = Vec::new();
                if dec.read_to_end(&mut out).is_err() {
                    write_http_json(
                        &mut stream,
                        400,
                        "Bad Request",
                        &serde_json::json!({"error": "invalid gzip body"}),
                        false,
                        false,
                    );
                    return;
                }
                out
            } else {
                raw_body
            };

            let stay = match serde_json::from_slice::<CancelRequest>(&body) {
                Ok(creq) if !creq.run_id.trim().is_empty() => {
                    let rid = creq.run_id.trim();
                    let active = state.cancels.cancel_run(rid);
                    state.budget.notify_all();
                    write_http_json(
                        &mut stream,
                        200,
                        "OK",
                        &serde_json::json!({
                            "ok": true,
                            "run_id": rid,
                            "cancelled_active_jobs": active,
                            "host": state.host,
                        }),
                        accept_gzip,
                        keep_alive,
                    )
                }
                _ => write_http_json(
                    &mut stream,
                    400,
                    "Bad Request",
                    &serde_json::json!({"error": "missing valid run_id"}),
                    false,
                    keep_alive,
                ),
            };
            if !stay {
                return;
            }
            continue;
        }

        if method == "POST" && path == "/solve" {
            if content_len > 64 * 1024 * 1024 {
                write_http_json(
                    &mut stream,
                    413,
                    "Payload Too Large",
                    &serde_json::json!({"error": "payload too large"}),
                    false,
                    false,
                );
                return;
            }
            let mut raw_body = vec![0u8; content_len];
            if let Err(e) = reader.read_exact(&mut raw_body) {
                write_http_json(
                    &mut stream,
                    400,
                    "Bad Request",
                    &serde_json::json!({"error": format!("read body: {e}")}),
                    false,
                    false,
                );
                return;
            }
            let body = if req_gzip {
                let mut dec = GzDecoder::new(&raw_body[..]);
                let mut out = Vec::new();
                if let Err(e) = dec.read_to_end(&mut out) {
                    write_http_json(
                        &mut stream,
                        400,
                        "Bad Request",
                        &serde_json::json!({"error": format!("gunzip body: {e}")}),
                        false,
                        false,
                    );
                    return;
                }
                out
            } else {
                raw_body
            };

            // Clear read timeout while solver runs (can take >60s on deep solves)
            let _ = stream.set_read_timeout(None);
            let stay = match execute_solve(&state, &body) {
                Ok(val) => {
                    state.completed_jobs.fetch_add(1, Ordering::Relaxed);
                    write_http_json(&mut stream, 200, "OK", &val, accept_gzip, keep_alive)
                }
                Err(SolveError::CacheMiss(h)) => write_http_json(
                    &mut stream,
                    409,
                    "Conflict",
                    &serde_json::json!({"error": "input_cache_miss", "input_hash": h}),
                    false,
                    keep_alive,
                ),
                Err(SolveError::Cancelled(reason)) => write_http_json(
                    &mut stream,
                    499,
                    "Client Closed Request",
                    &serde_json::json!({"cancelled": true, "reason": reason}),
                    false,
                    keep_alive,
                ),
                Err(SolveError::Failed(err)) => {
                    state.failed_jobs.fetch_add(1, Ordering::Relaxed);
                    write_http_json(
                        &mut stream,
                        500,
                        "Internal Server Error",
                        &serde_json::json!({"error": err}),
                        false,
                        keep_alive,
                    )
                }
            };
            if !stay {
                return;
            }
            continue;
        }

        let stay = write_http_json(
            &mut stream,
            404,
            "Not Found",
            &serde_json::json!({"error": "not found"}),
            false,
            keep_alive,
        );
        if !stay {
            return;
        }
    }
}

fn main() {
    #[cfg(target_os = "windows")]
    win_sys::disable_eco_qos_and_boost();

    init_solver_globals();

    let args: Vec<String> = std::env::args().collect();
    let get = |k: &str| -> Option<String> {
        args.iter()
            .position(|x| x == k)
            .and_then(|i| args.get(i + 1))
            .cloned()
    };

    let host = get("--host").unwrap_or_else(|| "0.0.0.0".to_string());
    let port: u16 = get("--port")
        .and_then(|s| s.parse().ok())
        .unwrap_or(8765);
    let cpus = std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(4);
    let default_max = cpus.saturating_sub(2).max(1);
    let max_threads: usize = get("--max-threads")
        .and_then(|s| s.parse().ok())
        .unwrap_or(default_max)
        .clamp(1, cpus.max(1));
    let _ignored_bin = get("--bin");
    let host_label = get("--name").unwrap_or_else(get_hostname);

    let os_name: &'static str = if cfg!(target_os = "windows") {
        "windows"
    } else if cfg!(target_os = "linux") {
        "linux"
    } else {
        "other"
    };

    let state = Arc::new(WorkerState {
        host: host_label,
        os: os_name,
        cpus,
        max_threads,
        budget: Arc::new(ThreadBudget::new(max_threads)),
        cancels: Arc::new(RunCancelRegistry::new()),
        stats: Mutex::new(SysStats::default()),
        raw_inputs: Mutex::new(HashMap::new()),
        prepared_cache: Mutex::new(HashMap::new()),
        completed_jobs: AtomicU64::new(0),
        failed_jobs: AtomicU64::new(0),
        req_seq: AtomicU64::new(0),
        started_at: Instant::now(),
    });

    // Background 1-second OS CPU% + RAM sampler
    {
        let st_ref = Arc::clone(&state);
        std::thread::spawn(move || {
            let mut prev = sample_cpu_ticks();
            loop {
                std::thread::sleep(Duration::from_millis(1000));
                let cur = sample_cpu_ticks();
                let cpu_pct = match (prev, cur) {
                    (Some((i0, t0)), Some((i1, t1))) if t1 > t0 => {
                        let di = i1.saturating_sub(i0) as f64;
                        let dt = t1.saturating_sub(t0) as f64;
                        ((1.0 - di / dt) * 100.0).clamp(0.0, 100.0)
                    }
                    _ => 0.0,
                };
                prev = cur;
                let (ram_free_mb, ram_total_mb) = sample_ram_mb();
                if let Ok(mut g) = st_ref.stats.lock() {
                    g.cpu_pct = cpu_pct;
                    g.ram_free_mb = ram_free_mb;
                    g.ram_total_mb = ram_total_mb;
                }
            }
        });
    }

    let addr = format!("{host}:{port}");
    let listener = TcpListener::bind(&addr)
        .unwrap_or_else(|e| panic!("failed to bind {addr}: {e}"));
    println!(
        "[finals-worker] listening on http://{addr} | host={} os={} cpus={} max_threads={} engine=in-process-shared-nfp",
        state.host, state.os, state.cpus, state.max_threads
    );

    for stream in listener.incoming() {
        match stream {
            Ok(s) => {
                let st = Arc::clone(&state);
                let _ = std::thread::Builder::new()
                    .stack_size(8 * 1024 * 1024)
                    .spawn(move || handle_client(s, st));
            }
            Err(e) => {
                eprintln!("[finals-worker] accept error: {e}");
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cancel_registry_isolates_run_ids_and_handles_late_cancel() {
        let reg = Arc::new(RunCancelRegistry::new());
        let (flag_a, guard_a) = reg.register_job("run_alpha");
        let (flag_b, guard_b) = reg.register_job("run_beta");

        assert!(!flag_a.load(Ordering::Acquire));
        assert!(!flag_b.load(Ordering::Acquire));

        // Cancel strictly run_alpha
        let active_a = reg.cancel_run("run_alpha");
        assert_eq!(active_a, 1);
        assert!(flag_a.load(Ordering::Acquire));
        assert!(!flag_b.load(Ordering::Acquire), "run_beta must remain uncancelled");

        // Late-arriving job for run_alpha immediately sees cancelled = true
        let (flag_a2, guard_a2) = reg.register_job("run_alpha");
        assert!(flag_a2.load(Ordering::Acquire));

        // Brand-new run_gamma is completely unaffected
        let (flag_c, guard_c) = reg.register_job("run_gamma");
        assert!(!flag_c.load(Ordering::Acquire));

        // Pre-cancel run_delta before any job arrives
        assert_eq!(reg.cancel_run("run_delta"), 0);
        let (flag_d, guard_d) = reg.register_job("run_delta");
        assert!(flag_d.load(Ordering::Acquire));

        drop(guard_a);
        drop(guard_a2);
        drop(guard_b);
        drop(guard_c);
        drop(guard_d);
    }

    #[test]
    fn thread_budget_wakes_and_releases_cleanly_on_cancel() {
        let budget = Arc::new(ThreadBudget::new(1));
        let holder = budget
            .acquire(1, Duration::from_secs(2), None)
            .expect("initial acquire");
        assert_eq!(budget.snapshot(), (1, 1));

        let cancel_flag = Arc::new(AtomicBool::new(false));
        let b_clone = Arc::clone(&budget);
        let c_clone = Arc::clone(&cancel_flag);
        let waiter = std::thread::spawn(move || {
            b_clone.acquire(1, Duration::from_secs(5), Some(&c_clone))
        });

        std::thread::sleep(Duration::from_millis(40));
        cancel_flag.store(true, Ordering::Release);
        budget.notify_all();

        let res = waiter.join().expect("waiter thread should not panic");
        assert!(matches!(res, Err(AcquireError::Cancelled)));
        assert_eq!(budget.snapshot(), (1, 1));

        drop(holder);
        assert_eq!(budget.snapshot(), (0, 0));
    }
}
