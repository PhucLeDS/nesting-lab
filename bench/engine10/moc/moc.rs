//! Mốc đo cho các lõi Rust. Chỉ có trong mã DO, khi dựng với `--cfg feature="measure"`.
//!
//! Chỉ đọc đồng hồ và cộng bộ đếm riêng của từng luồng. Không có gì trong engine đọc lại số nào ở đây, không khóa luồng,
//! không gọi số ngẫu nhiên, không in ra stdout hay stderr. Mỗi mốc trong engine là một dòng, ngay dưới một dòng
//! `#[cfg(feature = "measure")]`; bỏ các cặp dòng đó thì ra đúng mã gốc. Dạng log: bench/engine10/LOG.md.
#![allow(dead_code)]
use std::{
    cell::Cell,
    fmt::{Display, Write as _},
    fs::{File, OpenOptions},
    io::Write as _,
    sync::{
        atomic::{AtomicU32, AtomicU64, Ordering::Relaxed},
        Mutex, OnceLock,
    },
    time::{Instant, SystemTime, UNIX_EPOCH},
};

/// Mỗi luồng luôn ở đúng một việc. 13 việc chung, `cho` (ngoài mọi đoạn được đo), rồi việc riêng của các engine.
pub const TEN: [&str; VIEC] = [
    "setup", "measure_all", "round", "order", "near", "anywhere", "coarse", "fine", "place", "reweigh", "real_edges",
    "restore", "plan", "cho", "lp", "nfp", "sync", "pairs", "disrupt", "push", "gravity", "slide", "fuse", "symmetry",
    "smooth", "patch", "polish", "whole", "qp", "anneal", "segment", "rows", "build", "other",
];
pub const VIEC: usize = 34;
pub const SETUP: usize = 0;
pub const MEASURE_ALL: usize = 1;
pub const ROUND: usize = 2;
pub const ORDER: usize = 3;
pub const NEAR: usize = 4;
pub const ANYWHERE: usize = 5;
pub const COARSE: usize = 6;
pub const FINE: usize = 7;
pub const PLACE: usize = 8;
pub const REWEIGH: usize = 9;
pub const REAL_EDGES: usize = 10;
pub const RESTORE: usize = 11;
pub const PLAN: usize = 12;
pub const CHO: usize = 13;
pub const LP: usize = 14;
pub const NFP: usize = 15;
pub const SYNC: usize = 16;
pub const PAIRS: usize = 17;
pub const DISRUPT: usize = 18;
pub const PUSH: usize = 19;
pub const GRAVITY: usize = 20;
pub const SLIDE: usize = 21;
pub const FUSE: usize = 22;
pub const SYMMETRY: usize = 23;
pub const SMOOTH: usize = 24;
pub const PATCH: usize = 25;
pub const POLISH: usize = 26;
pub const WHOLE: usize = 27;
pub const QP: usize = 28;
pub const ANNEAL: usize = 29;
pub const SEGMENT: usize = 30;
pub const ROWS: usize = 31;
pub const BUILD: usize = 32;
pub const OTHER: usize = 33;

/// Bộ đếm của từng luồng, riêng cho từng lõi.
pub const DEM: [&str; 13] = [
    "cut_short", "moves", "moved", "rounds", "real_checks", "real_failed", "thu_gop", "thu_gop_ms", "whole", "swaps", "lns", "shrinks",
    "cleared",
];
pub const CUT_SHORT: usize = 0;
pub const MOVES: usize = 1;
pub const MOVED: usize = 2;
pub const ROUNDS: usize = 3;
pub const REAL_CHECKS: usize = 4;
pub const REAL_FAILED: usize = 5;
const THU_GOP: usize = 6;
const THU_GOP_MS: usize = 7;
pub const WHOLES: usize = 8;
pub const SWAPS: usize = 9;
pub const LNS: usize = 10;
pub const SHRINKS: usize = 11;
/// Lần tìm chỗ dừng sớm vì đã hết chồng.
pub const CLEARED: usize = 12;

/// Số lõi khác nhau trong một tiến trình, và số dòng `try` ghi riêng trước khi gộp.
const LOI: usize = 4;
static TOI_DA_THU: AtomicU32 = AtomicU32::new(20_000);
const CHUA: u32 = u32::MAX;
/// Cứ chừng này phép tính giá thì bấm giờ từng phần của một phép.
const MAU: u32 = 1021;
/// Kết quả của việc mà luồng số k đang chờ, khi việc đó chạy ở luồng khác.
static NHO: [AtomicU64; 256] = [const { AtomicU64::new(0) }; 256];

struct Goc {
    ms: f64,
    tick: u64,
    luc: Instant,
}
static GOC: OnceLock<Goc> = OnceLock::new();
static RA: OnceLock<Option<File>> = OnceLock::new();
static SO_LUONG: AtomicU32 = AtomicU32::new(0);
/// Mỗi luồng ghi số cộng dồn sau chừng này nhịp CPU, khoảng 0,8 giây.
static NHIP_GHI: AtomicU64 = AtomicU64::new(2_000_000_000);
static SO_THU: AtomicU32 = AtomicU32::new(0);
static TEN_LOI: Mutex<Vec<&'static str>> = Mutex::new(Vec::new());

#[inline(always)]
fn tick() -> u64 {
    // SAFETY: chỉ đọc bộ đếm nhịp của CPU x86-64.
    #[allow(unused_unsafe)]
    unsafe {
        std::arch::x86_64::_rdtsc()
    }
}

fn goc() -> &'static Goc {
    GOC.get_or_init(|| {
        let ns = |d: Result<std::time::Duration, _>| d.map(|d: std::time::Duration| d.as_nanos() as f64).unwrap_or(0.);
        let luc = SystemTime::now();
        let t0 = std::env::var("MOC_T0").ok().and_then(|t| t.parse::<u64>().ok());
        let t0 = t0.map_or(luc, |t| UNIX_EPOCH + std::time::Duration::from_nanos(t));
        Goc { ms: ns(luc.duration_since(t0)) / 1e6, tick: tick(), luc: Instant::now() }
    })
}

/// Số mili giây của một nhịp CPU, đo từ lúc tiến trình bắt đầu tới giờ.
fn he() -> f64 {
    let g = goc();
    g.luc.elapsed().as_secs_f64() * 1e3 / tick().saturating_sub(g.tick).max(1) as f64
}

fn ms_cua(t: u64, he: f64) -> f64 {
    goc().ms + (t as f64 - goc().tick as f64) * he
}

/// Mili giây từ lúc khung bấm giờ.
pub fn gio() -> f64 {
    let g = goc();
    g.ms + g.luc.elapsed().as_secs_f64() * 1e3
}

/// Tệp log của tiến trình này; không có MOC_DIR thì không ghi gì.
fn ra() -> Option<&'static File> {
    RA.get_or_init(|| {
        let g = goc();
        let dir = std::env::var_os("MOC_DIR")?;
        let ten = std::env::current_exe().ok()?.file_name()?.to_string_lossy().into_owned();
        let pid = std::process::id();
        let tep = std::path::Path::new(&dir).join(format!("{ten}-{pid}.jsonl"));
        let f = OpenOptions::new().create(true).append(true).open(tep).ok()?;
        let _ = (&f).write_all(format!("{{\"k\":\"dau\",\"t\":{:.3},\"ten\":\"{ten}\",\"pid\":{pid}}}\n", g.ms).as_bytes());
        Some(f)
    })
    .as_ref()
}

/// Một lần gọi hệ thống cho mỗi lần ghi: tiến trình bị giết thì những dòng đã ghi vẫn còn.
fn ghi(dong: &str) {
    if let Some(mut f) = ra() {
        let _ = f.write_all(dong.as_bytes());
    }
}

/// Giá trị JSON: số thì để nguyên, vô hạn hay không phải số thì `null`.
fn so_json(v: impl Display) -> String {
    let s = v.to_string();
    if matches!(s.as_str(), "NaN" | "inf" | "-inf") { "null".into() } else { s }
}
fn chu_json(v: impl Display) -> String {
    let s: String = v.to_string().chars().map(|c| if c.is_control() || c == '"' || c == '\\' { ' ' } else { c }).collect();
    format!("\"{s}\"")
}

struct Luong {
    so: Cell<u32>,
    loi: Cell<usize>,
    viec: Cell<usize>,
    dau: Cell<u64>,
    cuoi: Cell<u64>,
    hen: Cell<u64>,
    nhip: [[Cell<u64>; VIEC]; LOI],
    gia: [[Cell<u64>; VIEC]; LOI],
    dem: [[Cell<u64>; DEM.len()]; LOI],
    gain: [[Cell<f64>; 4]; LOI],
    luot: Cell<u32>,
    mau: [Cell<u64>; 4],
}

thread_local! {
    static L: Luong = const {
        Luong {
            so: Cell::new(CHUA),
            loi: Cell::new(0),
            viec: Cell::new(CHO),
            dau: Cell::new(0),
            cuoi: Cell::new(0),
            hen: Cell::new(0),
            nhip: [const { [const { Cell::new(0) }; VIEC] }; LOI],
            gia: [const { [const { Cell::new(0) }; VIEC] }; LOI],
            dem: [const { [const { Cell::new(0) }; DEM.len()] }; LOI],
            gain: [const { [const { Cell::new(0.) }; 4] }; LOI],
            luot: Cell::new(0),
            mau: [const { Cell::new(0) }; 4],
        }
    };
}

impl Luong {
    #[cold]
    fn mo(&self, t: u64) {
        goc();
        self.so.set(SO_LUONG.fetch_add(1, Relaxed));
        self.dau.set(t);
        self.cuoi.set(t);
        self.hen.set(t + NHIP_GHI.load(Relaxed));
    }

    /// Giờ từ lần đổi việc trước tới bây giờ thuộc về việc cũ. Trả về việc cũ.
    #[inline]
    fn sang(&self, loi: usize, viec: usize) -> (usize, usize) {
        let mut t = tick();
        if self.so.get() == CHUA {
            self.mo(t);
        }
        t = t.max(self.cuoi.get());
        let cu = (self.loi.get(), self.viec.get());
        let o = &self.nhip[cu.0][cu.1];
        o.set(o.get() + (t - self.cuoi.get()));
        self.cuoi.set(t);
        self.loi.set(loi);
        self.viec.set(viec);
        if t > self.hen.get() {
            self.chup();
        }
        cu
    }

    /// Ghi số cộng dồn từ đầu luồng. Người đọc lấy dòng cuối của mỗi luồng.
    #[cold]
    fn chup(&self) {
        self.hen.set(self.cuoi.get() + NHIP_GHI.load(Relaxed));
        if self.so.get() == CHUA || ra().is_none() {
            return;
        }
        let ten_loi = TEN_LOI.lock().map(|v| v.clone()).unwrap_or_default();
        let (he, so) = (he(), self.so.get());
        let (t0, t1) = (ms_cua(self.dau.get(), he), ms_cua(self.cuoi.get(), he));
        let mut s = String::with_capacity(1024);
        let _ = write!(s, "{{\"k\":\"slots\",\"luong\":{so},\"t0\":{t0:.3},\"t1\":{t1:.3},\"ns\":{{");
        let mut phay = "";
        for (k, nhip) in self.nhip.iter().enumerate() {
            for (v, n) in nhip.iter().enumerate().filter(|(_, n)| n.get() > 0) {
                let dau = ten_loi.get(k).copied().unwrap_or("");
                let _ = write!(s, "{phay}\"{dau}.{}\":{:.0}", TEN[v], n.get() as f64 * he * 1e6);
                phay = ",";
            }
        }
        s.push_str("}}\n");
        for k in 0..LOI {
            let gia: u64 = self.gia[k].iter().map(Cell::get).sum();
            if gia == 0 && self.dem[k].iter().all(|c| c.get() == 0) {
                continue;
            }
            let ai = ten_loi.get(k).copied().unwrap_or("");
            let _ = write!(s, "{{\"k\":\"count\",\"ai\":\"{ai}\",\"luong\":{so},\"t\":{t1:.3},\"prices\":{gia}");
            for (ten, c) in DEM.iter().zip(&self.dem[k]).filter(|(_, c)| c.get() > 0) {
                let _ = write!(s, ",\"{ten}\":{}", c.get());
            }
            let g = &self.gain[k];
            let _ = write!(s, ",\"gain\":[{:.3},{:.3},{:.3},{:.3}],\"gia\":{{", g[0].get(), g[1].get(), g[2].get(), g[3].get());
            let mut phay = "";
            for (v, n) in self.gia[k].iter().enumerate().filter(|(_, n)| n.get() > 0) {
                let _ = write!(s, "{phay}\"{}\":{}", TEN[v], n.get());
                phay = ",";
            }
            s.push_str("}}\n");
        }
        if self.mau[3].get() > 0 {
            let ns = |k: usize| self.mau[k].get() as f64 * he * 1e6;
            let _ = write!(s, "{{\"k\":\"mau\",\"luong\":{so},\"t\":{t1:.3},\"lan\":{},", self.mau[3].get());
            let _ = write!(s, "\"ns\":[{:.0},{:.0},{:.0}]}}\n", ns(0), ns(1), ns(2));
        }
        ghi(&s);
    }
}

impl Drop for Luong {
    fn drop(&mut self) {
        if self.so.get() != CHUA {
            self.sang(self.loi.get(), self.viec.get());
            self.chup();
        }
    }
}

fn so_loi(ai: &'static str) -> usize {
    let mut v = TEN_LOI.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(k) = v.iter().position(|t| *t == ai) {
        return k;
    }
    if v.len() < LOI {
        v.push(ai);
    }
    v.len() - 1
}

/// Lõi chạy ngắn, hay bị giết giữa chừng, thì ghi dày hơn để mất ít hơn. Gọi trước khi mở luồng.
pub fn nhip_ghi(nhip: u64) {
    NHIP_GHI.store(nhip, Relaxed);
}

/// Engine gọi lõi vài trăm lần mỗi lượt thì mỗi tiến trình ghi ít dòng `try` hơn.
pub fn toi_da_thu(so: u32) {
    TOI_DA_THU.store(so, Relaxed);
}

/// Từ đây luồng này làm việc khác.
#[inline]
pub fn vao(viec: usize) {
    let _ = L.try_with(|l| l.sang(l.loi.get(), viec));
}

#[inline]
pub fn dang(viec: usize) -> bool {
    L.try_with(|l| l.viec.get() == viec).unwrap_or(false)
}

/// Tới hết khối thì quay về việc trước đó.
pub struct Trong(usize, usize);
#[inline]
pub fn trong(viec: usize) -> Trong {
    let (loi, cu) = L.try_with(|l| l.sang(l.loi.get(), viec)).unwrap_or((0, CHO));
    Trong(loi, cu)
}
/// Như trên, và từ đây là lõi tên `ai`. Luồng phụ của một lõi cũng mở bằng hàm này.
pub fn trong_loi(ai: &'static str, viec: usize) -> Trong {
    let k = so_loi(ai);
    let (loi, cu) = L.try_with(|l| l.sang(k, viec)).unwrap_or((0, CHO));
    Trong(loi, cu)
}
impl Drop for Trong {
    #[inline]
    fn drop(&mut self) {
        let _ = L.try_with(|l| l.sang(self.0, self.1));
    }
}

#[inline]
pub fn dem(gi: usize, them: u64) {
    let _ = L.try_with(|l| {
        let c = &l.dem[l.loi.get()][gi];
        c.set(c.get() + them);
    });
}

/// Một phép tính giá, trong việc đang làm.
#[inline]
pub fn gia(dung_som: bool) {
    let _ = L.try_with(|l| {
        let c = &l.gia[l.loi.get()][l.viec.get()];
        c.set(c.get() + 1);
        if dung_som {
            let c = &l.dem[l.loi.get()][CUT_SHORT];
            c.set(c.get() + 1);
        }
    });
}
/// Nhiều phép tính giá một lượt, khi lõi có sẵn bộ đếm.
#[inline]
pub fn gia_n(n: u64) {
    let _ = L.try_with(|l| {
        let c = &l.gia[l.loi.get()][l.viec.get()];
        c.set(c.get() + n);
    });
}

/// Bấm giờ một phần 1021 số phép tính giá: `lap` là lúc bắt đầu, `phan` ghi phần 0, 1, 2 của phép đó.
#[inline]
pub fn mau() -> Option<u64> {
    L.try_with(|l| {
        l.luot.set(l.luot.get() + 1);
        (l.luot.get() % MAU == 0).then(|| {
            l.mau[3].set(l.mau[3].get() + 1);
            tick()
        })
    })
    .unwrap_or(None)
}
#[inline]
pub fn phan(lap: &mut Option<u64>, k: usize) {
    if let Some(t) = lap {
        let nay = tick();
        let _ = L.try_with(|l| l.mau[k].set(l.mau[k].get() + nay.saturating_sub(*t)));
        *t = nay;
    }
}

/// Số của luồng này, để luồng khác báo kết quả về bằng `nho`.
pub fn toi() -> u32 {
    so_luong()
}
/// Chiều dài mà việc đang mở của luồng `luong` làm ra: thành trường `dai1` của dòng `nest` hay `lp` đang mở.
pub fn nho(luong: u32, dai: f64) {
    NHO[luong as usize % NHO.len()].store(dai.to_bits(), Relaxed);
}

/// Một lần dời mảnh: giá chỗ cũ, rồi giá tốt nhất sau từng bước near, anywhere, coarse, fine.
#[inline]
pub fn doi(v: [f64; 5]) {
    dem(MOVES, 1);
    let all = v[0] - v[4];
    if all > 0. && all.is_finite() && v.iter().all(|x| x.is_finite()) {
        dem(MOVED, 1);
        let _ = L.try_with(|l| {
            for k in 0..4 {
                let c = &l.gain[l.loi.get()][k];
                c.set(c.get() + (v[k] - v[k + 1]) / all);
            }
        });
    }
}

/// Giây CPU của tiến trình và các tiến trình con đã xong. Linux đếm theo bước 10 ms.
fn cpu() -> Option<f64> {
    let chu = std::fs::read_to_string("/proc/self/stat").ok()?;
    let nhip: f64 = chu.rsplit_once(')')?.1.split_whitespace().skip(11).take(4).filter_map(|x| x.parse::<f64>().ok()).sum();
    Some(nhip / 100.)
}

/// Bắt đầu một giai đoạn: read, plan, nest, polish, certify, write, idle.
pub fn mark(ten: &str, giai_doan: &str) {
    if ra().is_some() {
        let cpu = cpu().map_or("null".to_string(), |c| so_json(c));
        ghi(&format!("{{\"k\":\"mark\",\"t\":{:.3},\"ten\":\"{ten}\",\"giai_doan\":\"{giai_doan}\",\"cpu\":{cpu}}}\n", gio()));
    }
}

/// Bằng chứng đường chạy thật.
pub fn route(ten: &str, gia_tri: impl Display) {
    ghi(&format!("{{\"k\":\"route\",\"t\":{:.3},\"ten\":\"{ten}\",\"gia_tri\":{}}}\n", gio(), chu_json(gia_tri)));
}

/// Một dòng log mở ở đây và ghi khi ra khỏi khối, dù ra bằng lối nào.
pub struct Dong {
    k: &'static str,
    t0: f64,
    chu: String,
    thu: Option<[u64; 2]>,
}
fn dem_thu() -> [u64; 2] {
    L.try_with(|l| [ROUNDS, MOVES].map(|k| l.dem[l.loi.get()][k].get())).unwrap_or([0; 2])
}
fn so_luong() -> u32 {
    L.try_with(|l| {
        l.sang(l.loi.get(), l.viec.get());
        l.so.get()
    })
    .unwrap_or(CHUA)
}
pub fn dong(k: &'static str) -> Dong {
    if matches!(k, "nest" | "lp") {
        nho(so_luong(), f64::NAN);
    }
    Dong { k, t0: gio(), chu: String::new(), thu: None }
}
/// Một lần thử một chiều dài: dòng `try`, có sẵn số vòng và số lần dời.
pub fn thu(ai: &str, kieu: impl Display, dai: impl Display) -> Dong {
    let mut d = dong("try");
    d.thu = Some(dem_thu());
    d.chu("ai", ai).chu("kieu", kieu).so("dai", dai);
    d
}
impl Dong {
    pub fn so(&mut self, ten: &str, v: impl Display) -> &mut Self {
        let _ = write!(self.chu, ",\"{ten}\":{}", so_json(v));
        self
    }
    pub fn chu(&mut self, ten: &str, v: impl Display) -> &mut Self {
        let _ = write!(self.chu, ",\"{ten}\":{}", chu_json(v));
        self
    }
    /// Giá trị đã là JSON, ví dụ một mảng.
    pub fn tho(&mut self, ten: &str, v: impl Display) -> &mut Self {
        let _ = write!(self.chu, ",\"{ten}\":{v}");
        self
    }
}
impl Drop for Dong {
    fn drop(&mut self) {
        let t1 = gio();
        if let Some(cu) = self.thu {
            if SO_THU.fetch_add(1, Relaxed) >= TOI_DA_THU.load(Relaxed) {
                dem(THU_GOP, 1);
                dem(THU_GOP_MS, (t1 - self.t0) as u64);
                return;
            }
            let moi = dem_thu();
            self.so("rounds", moi[0] - cu[0]).so("moves", moi[1] - cu[1]);
        }
        if matches!(self.k, "nest" | "lp") {
            let dai = f64::from_bits(NHO[so_luong() as usize % NHO.len()].load(Relaxed));
            if dai.is_finite() {
                self.so("dai1", dai);
            }
        }
        ghi(&format!("{{\"k\":\"{}\",\"t0\":{:.3},\"t1\":{t1:.3},\"luong\":{}{}}}\n", self.k, self.t0, so_luong(), self.chu));
    }
}

/// Dòng tự do: `chu` là phần trong ngoặc nhọn, bắt đầu bằng dấu phẩy, đã là JSON.
pub fn x(k: &str, chu: &str) {
    ghi(&format!("{{\"k\":\"{k}\",\"t\":{:.3}{chu}}}\n", gio()));
}

/// Trước khi tiến trình tự tắt: ghi nốt số của luồng này.
pub fn xa() {
    let _ = L.try_with(|l| {
        l.sang(l.loi.get(), l.viec.get());
        l.chup();
    });
}
