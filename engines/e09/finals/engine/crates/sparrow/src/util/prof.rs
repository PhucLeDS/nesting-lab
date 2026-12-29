// KAS: P7 -- lightweight per-Separator profiling counters.
// The struct always exists (so call sites need no cfg); the timing fields are only filled when the
// `prof` cargo feature is enabled. `evals/moves/iterations/n_separate` are always maintained (free).

use std::ops::AddAssign;

#[derive(Debug, Clone, Copy, Default)]
pub struct ProfCounters {
    /// number of `separate()` calls
    pub n_separate: u64,
    /// number of master iterations (`move_items_multi` calls)
    pub n_iter: u64,
    /// total `search_placement` evaluations (summed over workers)
    pub evals: u64,
    /// total item moves (summed over workers)
    pub moves: u64,
    /// wall time (ns) spent inside `separate()`
    pub sep_wall_ns: u64,
    // ---- only with feature `prof` ----
    /// wall time (ns) of whole `move_items_multi` calls
    pub multi_wall_ns: u64,
    /// time (ns) master spends on `prob.save()` before the parallel section
    pub master_save_ns: u64,
    /// sum over workers (ns) of `worker.load()` (restore + ct clone)
    pub worker_load_ns: u64,
    /// sum over workers (ns) of `worker.move_items()` (the useful work)
    pub worker_move_ns: u64,
    /// time (ns) master spends choosing the best worker and restoring it (+ ct clone) after the parallel section
    pub pick_restore_ns: u64,
}

impl AddAssign for ProfCounters {
    fn add_assign(&mut self, o: Self) {
        self.n_separate += o.n_separate;
        self.n_iter += o.n_iter;
        self.evals += o.evals;
        self.moves += o.moves;
        self.sep_wall_ns += o.sep_wall_ns;
        self.multi_wall_ns += o.multi_wall_ns;
        self.master_save_ns += o.master_save_ns;
        self.worker_load_ns += o.worker_load_ns;
        self.worker_move_ns += o.worker_move_ns;
        self.pick_restore_ns += o.pick_restore_ns;
    }
}
