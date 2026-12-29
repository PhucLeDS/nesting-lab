use crate::consts::{PRE_REFINE_CD_R_STEPS, PRE_REFINE_CD_TL_RATIOS, SND_REFINE_CD_R_STEPS, SND_REFINE_CD_TL_RATIOS, UNIQUE_SAMPLE_THRESHOLD};
use crate::eval::sample_eval::{SampleEval, SampleEvaluator};
use crate::sample::best_samples::BestSamples;
use crate::sample::coord_descent::{refine_coord_desc, CDConfig};
use crate::sample::uniform_sampler::UniformBBoxSampler;
use jagua_rs::entities::{Item, Layout, PItemKey};
use jagua_rs::geometry::geo_enums::RotationRange;
use jagua_rs::geometry::primitives::Rect;
use jagua_rs::geometry::DTransformation;
use log::debug;
use rand::{Rng, RngExt};

#[derive(Debug, Clone, Copy)]
pub struct SampleConfig {
    pub n_container_samples: usize,
    pub n_focussed_samples: usize,
    pub n_coord_descents: usize,
}

/// Best position for the placed item `pk`, with the evaluator that is switched on
pub fn search_item(l: &Layout, item: &Item, pk: PItemKey, ct: &crate::quantify::tracker::CollisionTracker, sc: SampleConfig, rng: &mut impl Rng) -> (Option<(DTransformation, SampleEval)>, usize) {
    // Under --quick, narrow most repairs to (10,10,1). Under --opt, zero-loss
    // early exit already stops easy repairs after a few evaluations, so keeping
    // the full (25,25,3) budget gives stronger escape moves on jammed pieces.
    let sc = if super::quick() && sc.n_container_samples < 100 && rng.random_bool(0.8) {
        SampleConfig { n_container_samples: 10, n_focussed_samples: 10, n_coord_descents: 1 }
    } else { sc };
    #[cfg(feature = "simd")]
    if crate::eval::fast::ON.load(std::sync::atomic::Ordering::Relaxed) {
        if super::opt() {
            if let Some(res) = crate::eval::nfp45::with_active_tab(|tab| {
                crate::eval::nfp45::Nfp45Evaluator::new(tab, l, item, pk, ct)
                    .map(|ev| search_placement(l, item, Some(pk), ev, sc, rng))
            })
            .flatten()
            {
                return res;
            }
        }
        return search_placement(l, item, Some(pk), crate::eval::fast::FastEvaluator::new(l, item, pk, ct), sc, rng);
    }
    search_placement(l, item, Some(pk), crate::eval::sep_evaluator::SeparationEvaluator::new(l, item, pk, ct), sc, rng)
}

/// Algorithm 6 and Figure 7 from https://doi.org/10.48550/arXiv.2509.13329
pub fn search_placement(l: &Layout, item: &Item, ref_pk: Option<PItemKey>, evaluator: impl SampleEvaluator, sample_config: SampleConfig, rng: &mut impl Rng) -> (Option<(DTransformation, SampleEval)>, usize) {
    let ref_pose = ref_pk.map(|pk| {
        let pi = &l.placed_items()[pk];
        (pi.d_transf(), pi.shape().bbox())
    });
    search_placement_ref(l.container().outer_cd().bbox(), item, ref_pose, evaluator, sample_config, rng)
}

/// Layout-free variant of `search_placement` taking `(cont_bbox, ref_pose)` directly (zero Layout/CDE touch).
pub fn search_placement_ref(cont: Rect, item: &Item, ref_pose: Option<(DTransformation, Rect)>, mut evaluator: impl SampleEvaluator, sample_config: SampleConfig, rng: &mut impl Rng) -> (Option<(DTransformation, SampleEval)>, usize) {
    let item_min_dim = f32::min(item.shape_cd().bbox().width(), item.shape_cd().bbox().height());

    let mut best_samples = BestSamples::new(sample_config.n_coord_descents, item_min_dim * UNIQUE_SAMPLE_THRESHOLD);

    let repair = (super::quick() || super::opt()) && ref_pose.is_some();

    //Create the two uniform samplers, one focussed around the reference placement, one for the whole container
    let focussed_sampler = match ref_pose {
        Some((dt, pi_bbox)) => {
            //Add the current placement (and evaluation) as a candidate
            let eval = evaluator.evaluate_sample(dt, Some(best_samples.upper_bound()));

            debug!("[S] Starting from: {:?}", (dt, eval));
            best_samples.report(dt, eval);

            //Create a uniform sampler focussed around the current placement
            UniformBBoxSampler::new(pi_bbox, item, cont)
        }
        None => None,
    };
    let container_sampler = UniformBBoxSampler::new(cont, item, cont);

    //Perform the focussed sampling
    if let Some(focussed_sampler) = focussed_sampler {
        // Replace some random probes with in-place turns. Coordinate descent
        // only translates discrete poses, so give each angle a chance first.
        let mut remaining = sample_config.n_focussed_samples;
        if let RotationRange::Discrete(angles) = item.allowed_orientations().rotations()
            && angles.len() <= remaining
        {
            let current = ref_pose.unwrap().0;
            for dt in focussed_sampler.turns_near(current).take(remaining) {
                let eval = evaluator.evaluate_sample(dt, Some(best_samples.upper_bound()));
                if super::opt() && repair && eval == (SampleEval::Clear { loss: 0.0 }) {
                    return (Some((dt, eval)), evaluator.n_evals());
                }
                best_samples.report(dt, eval);
                remaining -= 1;
            }
        }
        for _ in 0..remaining {
            let dt = focussed_sampler.sample(rng);
            let eval = evaluator.evaluate_sample(dt, Some(best_samples.upper_bound()));
            if super::opt() && repair && eval == (SampleEval::Clear { loss: 0.0 }) {
                return (Some((dt, eval)), evaluator.n_evals());
            }
            best_samples.report(dt, eval);
        }
    }

    //Perform the container-wide sampling
    if let Some(container_sampler) = container_sampler {
        let remaining = sample_config.n_container_samples;
        for _ in 0..remaining {
            let dt = container_sampler.sample(rng);
            let eval = evaluator.evaluate_sample(dt, Some(best_samples.upper_bound()));
            if super::opt() && repair && eval == (SampleEval::Clear { loss: 0.0 }) {
                return (Some((dt, eval)), evaluator.n_evals());
            }
            best_samples.report(dt, eval);
        }
    }

    //Refine some of the best random samples to a local minimum in two steps:

    //1. Do a first refinement of all 'best samples' using coordinate descent
    for start in best_samples.samples.clone() {
        if repair && start.1 == (SampleEval::Clear { loss: 0.0 }) {
            return (Some(start), evaluator.n_evals());
        }
        let descended = refine_coord_desc(start, &mut evaluator, prerefine_cd_config(item), rng);
        if repair && descended.1 == (SampleEval::Clear { loss: 0.0 }) {
            return (Some(descended), evaluator.n_evals());
        }
        best_samples.report(descended.0, descended.1);
    }


    //2. Take the best one and do an even finer coordinate descent refinement
    let final_sample = best_samples.best().map(|s|
        refine_coord_desc(s, &mut evaluator, final_refine_cd_config(item), rng)
    );

    debug!("[S] {} samples evaluated, final: {:?}",evaluator.n_evals(),final_sample);
    (final_sample, evaluator.n_evals())
}

fn prerefine_cd_config(item: &Item) -> CDConfig {
    let item_min_dim = f32::min(item.shape_cd().bbox().width(), item.shape_cd().bbox().height());
    let wiggle = item.allowed_orientations().rotations() == &RotationRange::Continuous;
    CDConfig {
        t_step_init: item_min_dim * PRE_REFINE_CD_TL_RATIOS.0,
        t_step_limit: item_min_dim * PRE_REFINE_CD_TL_RATIOS.1,
        r_step_init: PRE_REFINE_CD_R_STEPS.0,
        r_step_limit: PRE_REFINE_CD_R_STEPS.1,
        wiggle,
    }
}

fn final_refine_cd_config(item: &Item) -> CDConfig {
    let item_min_dim = f32::min(item.shape_cd().bbox().width(), item.shape_cd().bbox().height());
    let wiggle = item.allowed_orientations().rotations() == &RotationRange::Continuous;
    CDConfig {
        t_step_init: item_min_dim * SND_REFINE_CD_TL_RATIOS.0,
        t_step_limit: item_min_dim * SND_REFINE_CD_TL_RATIOS.1,
        r_step_init: SND_REFINE_CD_R_STEPS.0,
        r_step_limit: SND_REFINE_CD_R_STEPS.1,
        wiggle
    }
}
