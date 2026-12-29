use crate::eval::collision_loss::CollisionLossEvaluator;
use crate::eval::sample_eval::{SampleEval, SampleEvaluator};
use crate::quantify::tracker::CollisionTracker;
use jagua_rs::collision_detection::hazards::collector::BasicHazardCollector;
use jagua_rs::collision_detection::hazards::filter::NoFilter;
use jagua_rs::collision_detection::hazards::{BasicHazardEntity, HazKey};
use jagua_rs::entities::{Item, Layout, PItemKey};
use jagua_rs::geometry::geo_traits::TransformableFrom;
use jagua_rs::geometry::primitives::SPolygon;
use jagua_rs::geometry::DTransformation;

pub struct SeparationEvaluator<'a> {
    layout: &'a Layout,
    item: &'a Item,
    collector: BasicHazardCollector,
    current_hazard: (HazKey, BasicHazardEntity),
    loss_evaluator: CollisionLossEvaluator<'a>,
    shape_buff: SPolygon,
    n_evals: usize,
    period: Option<crate::quantify::tracker::Period>,
}

impl<'a> SeparationEvaluator<'a> {
    pub fn new(
        layout: &'a Layout,
        item: &'a Item,
        current_pk: PItemKey,
        ct: &'a CollisionTracker,
    ) -> Self {
        let current_entity = BasicHazardEntity::from((current_pk, &layout.placed_items()[current_pk]));
        let current_haz_key = layout
            .cde()
            .haz_key(&current_entity)
            .expect("placed item should be registered in the CDE");
        let current_hazard = (current_haz_key, current_entity);

        Self {
            layout,
            item,
            collector: BasicHazardCollector::with_capacity(layout.placed_items().len() + 1),
            current_hazard,
            loss_evaluator: CollisionLossEvaluator::new(layout, ct, current_pk),
            shape_buff: item.shape_cd().as_ref().clone(),
            n_evals: 0,
            period: ct.period,
        }
    }
}

impl<'a> SeparationEvaluator<'a> {
    /// Same as `evaluate_sample`, summed over the images of the item shifted by -w, 0 and +w.
    fn evaluate_periodic(&mut self, p: crate::quantify::tracker::Period, dt: DTransformation, upper_bound: Option<SampleEval>) -> SampleEval {
        let _t = crate::prof::now();
        let r = self.evaluate_periodic_(p, dt, upper_bound);
        crate::prof::add(1, _t);
        r
    }
    #[inline(always)]
    fn evaluate_periodic_(&mut self, p: crate::quantify::tracker::Period, dt: DTransformation, upper_bound: Option<SampleEval>) -> SampleEval {
        self.n_evals += 1;
        let cde = self.layout.cde();
        let loss_bound = match upper_bound {
            Some(SampleEval::Collision { loss }) => loss,
            Some(SampleEval::Clear { .. }) => 0.0,
            _ => f32::INFINITY,
        };
        let dt = p.wrap(dt);
        let (x, y) = dt.translation();
        let mut any = false;
        for (i, dx) in std::iter::once(0.0).chain(p.offsets()).enumerate() {
            let img = DTransformation::new(dt.rotation(), (x + dx, y));
            let t = crate::prof::now();
            let shape = self.shape_buff.transform_from(self.item.shape_cd().as_ref(), &img.compose());
            crate::prof::add(2, t);
            self.collector.clear();
            self.collector.insert(self.current_hazard.0, self.current_hazard.1);
            if i == 0 {
                self.loss_evaluator.reload(loss_bound, shape);
                let sl = p.self_loss(shape);
                if sl > 0.0 { any = true; if self.loss_evaluator.add_container_loss(sl) { return SampleEval::Invalid; } }
            } else if p.out_of_reach(&shape.bbox()) { continue; } else { self.loss_evaluator.reload_image(shape); }
            let mut should_stop = |hazard| {
                if i > 0 && matches!(hazard, BasicHazardEntity::Exterior) { return false; }
                any = true;
                self.loss_evaluator.add(hazard, shape)
            };
            let t = crate::prof::now();
            let stop = cde.collect_surrogate_collisions_until(shape, &NoFilter, &mut self.collector, &mut should_stop);
            crate::prof::add(3, t);
            if stop { return SampleEval::Invalid; }
            let t = crate::prof::now();
            let stop = cde.collect_poly_collisions_until(shape, &NoFilter, &mut self.collector, &mut should_stop);
            crate::prof::add(4, t);
            if stop { return SampleEval::Invalid; }
        }
        if any { SampleEval::Collision { loss: self.loss_evaluator.loss() } } else { SampleEval::Clear { loss: 0.0 } }
    }
}

impl<'a> SampleEvaluator for SeparationEvaluator<'a> {
    /// Evaluates a transformation. An upper bound can be provided to early terminate the process.
    /// Algorithm 7 from https://doi.org/10.48550/arXiv.2509.13329
    fn evaluate_sample(&mut self, dt: DTransformation, upper_bound: Option<SampleEval>) -> SampleEval {
        if let Some(p) = self.period { return self.evaluate_periodic(p, dt, upper_bound); }
        self.n_evals += 1;
        let cde = self.layout.cde();

        // Calculate an upper bound of quantification, above which samples are guaranteed to be rejected (because they are dominated by previous ones).
        let loss_bound = match upper_bound {
            Some(SampleEval::Collision { loss }) => loss,
            Some(SampleEval::Clear { .. }) => 0.0,
            _ => f32::INFINITY,
        };
        let shape = self
            .shape_buff
            .transform_from(self.item.shape_cd().as_ref(), &dt.compose());
        self.collector.clear();
        // Mark the moving item's existing hazard as already collected so traversal skips it.
        self.collector.insert(self.current_hazard.0, self.current_hazard.1);
        let n_ignored_hazards = self.collector.len();
        self.loss_evaluator.reload(loss_bound, shape);

        let mut should_stop = |hazard| self.loss_evaluator.add(hazard, shape);
        let stopped_during_surrogate_check = cde.collect_surrogate_collisions_until(
            shape,
            &NoFilter,
            &mut self.collector,
            &mut should_stop,
        );

        match stopped_during_surrogate_check {
            true => SampleEval::Invalid,
            false => {
                let stopped_during_precise_check = cde.collect_poly_collisions_until(
                    shape,
                    &NoFilter,
                    &mut self.collector,
                    &mut should_stop,
                );

                match stopped_during_precise_check {
                    true => SampleEval::Invalid,
                    false if self.collector.len() == n_ignored_hazards => {
                        SampleEval::Clear { loss: 0.0 }
                    }
                    false => SampleEval::Collision {
                        loss: self.loss_evaluator.loss(),
                    },
                }
            }
        }
    }

    fn n_evals(&self) -> usize {
        self.n_evals
    }
}
