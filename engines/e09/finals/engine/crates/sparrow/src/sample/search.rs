use crate::consts::{PRE_REFINE_CD_R_STEPS, PRE_REFINE_CD_TL_RATIOS, SND_REFINE_CD_R_STEPS, SND_REFINE_CD_TL_RATIOS, UNIQUE_SAMPLE_THRESHOLD};
use crate::eval::sample_eval::{SampleEval, SampleEvaluator};
use crate::sample::best_samples::BestSamples;
use crate::sample::coord_descent::{refine_coord_desc, CDConfig};
use crate::sample::uniform_sampler::UniformBBoxSampler;
use jagua_rs::entities::{Item, Layout, PItemKey};
use jagua_rs::geometry::geo_enums::RotationRange;
use jagua_rs::geometry::DTransformation;
use log::debug;
use rand::{Rng, RngExt};
use jagua_rs::geometry::geo_traits::TransformableFrom;

#[derive(Debug, Clone, Copy)]
pub struct SampleConfig {
    pub n_container_samples: usize,
    pub n_focussed_samples: usize,
    pub n_coord_descents: usize,
}

/// Algorithm 6 and Figure 7 from https://doi.org/10.48550/arXiv.2509.13329
pub fn search_placement(l: &Layout, item: &Item, ref_pk: Option<PItemKey>, evaluator: impl SampleEvaluator, sample_config: SampleConfig, rng: &mut impl Rng) -> (Option<(DTransformation, SampleEval)>, usize) {
    search_placement_ext(l, item, ref_pk, evaluator, sample_config, rng, &[], &[])
}

/// V3-D17: `search_placement` plus extra candidate poses (pose clones) evaluated before the random sampling.
pub fn search_placement_ext(l: &Layout, item: &Item, ref_pk: Option<PItemKey>, mut evaluator: impl SampleEvaluator, sample_config: SampleConfig, rng: &mut impl Rng, extra: &[DTransformation], voids: &[(f32, f32, f32)]) -> (Option<(DTransformation, SampleEval)>, usize) {
    let item_min_dim = f32::min(item.shape_cd().bbox().width(), item.shape_cd().bbox().height());

    let mut best_samples = BestSamples::new(sample_config.n_coord_descents, item_min_dim * UNIQUE_SAMPLE_THRESHOLD);

    // V3-D17 M4: bias rotations towards those of same-type copies (and +180)
    let bias_rots: Vec<f32> = {
        let n = crate::config::knobs().rot_bias;
        if n == 0 || item.allowed_orientations().rotations() != &RotationRange::Continuous { vec![] } else {
            use rand::seq::IteratorRandom;
            let it = item.idx();
            let mut v: Vec<f32> = l.placed_items().iter()
                .filter(|(k, pi)| Some(*k) != ref_pk && pi.item().idx() == it)
                .map(|(_, pi)| pi.d_transf().rotation())
                .choose_multiple(rng, n);
            let plus: Vec<f32> = v.iter().map(|r| r + std::f32::consts::PI).collect();
            v.extend(plus);
            v
        }
    };

    //Create the two uniform samplers, one focussed around the reference placement, one for the whole container
    let focussed_sampler = match ref_pk {
        Some(ref_pk) => {
            //Add the current placement (and evaluation) as a candidate
            let dt = l.placed_items()[ref_pk].d_transf();
            let eval = evaluator.evaluate_sample(dt, Some(best_samples.upper_bound()));

            debug!("[S] Starting from: {:?}", (dt, eval));
            best_samples.report(dt, eval);

            //Create a uniform sampler focussed around the current placement
            let pi_bbox = l.placed_items()[ref_pk].shape().bbox();
            UniformBBoxSampler::new_with_rots(pi_bbox, item, l.container().outer_cd().bbox(), &bias_rots)
        }
        None => None,
    };
    let container_sampler = UniformBBoxSampler::new_with_rots(l.container().outer_cd().bbox(), item, l.container().outer_cd().bbox(), &bias_rots);

    // V3-D17: evaluate cloned poses
    for &dt in extra {
        let eval = evaluator.evaluate_sample(dt, Some(best_samples.upper_bound()));
        best_samples.report(dt, eval);
    }

    //Perform the focussed sampling
    if let Some(focussed_sampler) = focussed_sampler {
        for _ in 0..sample_config.n_focussed_samples {
            let dt = focussed_sampler.sample(rng);
            let eval = evaluator.evaluate_sample(dt, Some(best_samples.upper_bound()));
            best_samples.report(dt, eval);
        }
    }

    // V3-D17 M6: contact-guided candidates replace a fraction of the container-wide samples
    let n_contact = (crate::config::knobs().contact_frac * sample_config.n_container_samples as f32).round() as usize;
    if n_contact > 0 {
        let mut cg = crate::sample::contact::ContactGen::new(l, item, ref_pk, rng);
        for _ in 0..n_contact {
            if let Some(dt) = cg.sample(rng) {
                let eval = evaluator.evaluate_sample(dt, Some(best_samples.upper_bound()));
                best_samples.report(dt, eval);
            }
        }
    }

    // V3-D17 M7: samples inside the largest empty discs
    let n_void = if voids.is_empty() { 0 } else { (crate::config::knobs().void_frac * sample_config.n_container_samples as f32).round() as usize };
    if n_void > 0 {
        let bb = item.shape_cd().bbox();
        let half = 0.5 * bb.width().min(bb.height());
        let w: Vec<f32> = voids.iter().map(|v| (-(v.2 / half).ln().abs()).exp()).collect();
        let wsum: f32 = w.iter().sum();
        for _ in 0..n_void {
            let mut u = rng.random_range(0.0..wsum);
            let mut vi = 0;
            for (i, wi) in w.iter().enumerate() { if u < *wi { vi = i; break; } u -= wi; vi = i; }
            let (vx, vy, vr) = voids[vi];
            let a = rng.random_range(0.0..std::f32::consts::TAU);
            let rr = 0.8 * vr * rng.random::<f32>().sqrt();
            let th = rng.random_range(0.0..std::f32::consts::TAU);
            let b0 = item.shape_cd().as_ref().clone().transform_from(item.shape_cd().as_ref(), &DTransformation::new(th, (0.0, 0.0)).compose()).bbox();
            let o = (0.5 * (b0.x_min + b0.x_max), 0.5 * (b0.y_min + b0.y_max));
            let dt = DTransformation::new(th, (vx + a.cos() * rr - o.0, vy + a.sin() * rr - o.1));
            let eval = evaluator.evaluate_sample(dt, Some(best_samples.upper_bound()));
            best_samples.report(dt, eval);
        }
    }

    //Perform the container-wide sampling
    if let Some(container_sampler) = container_sampler {
        for _ in 0..(sample_config.n_container_samples - (n_contact + n_void).min(sample_config.n_container_samples)) {
            let dt = container_sampler.sample(rng);
            let eval = evaluator.evaluate_sample(dt, Some(best_samples.upper_bound()));
            best_samples.report(dt, eval);
        }
    }

    //Refine some of the best random samples to a local minimum in two steps:

    //1. Do a first refinement of all 'best samples' using coordinate descent
    for start in best_samples.samples.clone() {
        let descended = refine_coord_desc(start, &mut evaluator, prerefine_cd_config(item), rng);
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
