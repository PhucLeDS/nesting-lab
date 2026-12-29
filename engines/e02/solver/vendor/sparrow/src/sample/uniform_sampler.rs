use itertools::Itertools;
use jagua_rs::entities::Item;
use jagua_rs::geometry::geo_enums::RotationRange;
use jagua_rs::geometry::geo_traits::TransformableFrom;
use jagua_rs::geometry::primitives::Rect;
use jagua_rs::geometry::{normalize_rotation, DTransformation};
use ordered_float::OrderedFloat;
use rand::prelude::IndexedRandom;
use rand::{Rng, RngExt};
use std::f32::consts::PI;
use std::ops::Range;

const ROT_N_SAMPLES: usize = 16; // number of rotations to sample for continuous rotation

/// A sampler that creates uniform samples for an item within a bounding box
#[derive(Clone, Debug)]
pub struct UniformBBoxSampler {
    /// The allowed poses and their corresponding x and y ranges
    pose_entries: Vec<PoseEntry>,
}

#[derive(Clone, Debug)]
struct PoseEntry {
    pub reflected: bool,
    pub r: f32,
    pub x_range: Range<f32>,
    pub y_range: Range<f32>,
}

// Reuse only geometry. A period change or a new focus window must still
// recompute the translation ranges. Bound the cache per worker, and keep
// the Arc alive so a newly loaded item cannot reuse a stale address.
struct Bounds {
    shape: std::sync::Arc<jagua_rs::geometry::primitives::SPolygon>,
    orientations: jagua_rs::geometry::AllowedOrientations,
    poses: Vec<(bool, f32, Rect)>,
}

impl Bounds {
    fn generate(item: &Item) -> impl Iterator<Item = (bool, f32, Rect)> + '_ {
        let mut buffer = item.shape_cd().as_ref().clone();
        allowed_poses(item).map(move |(reflected, r)| {
            let pose = DTransformation::new(r, (0.0, 0.0)).with_reflection(reflected);
            let bbox = buffer.transform_from(item.shape_cd(), &pose.compose()).bbox();
            (reflected, r, bbox)
        })
    }

    fn new(item: &Item) -> Self {
        let poses = Self::generate(item).collect();
        Self { shape: item.shape_cd().clone(), orientations: item.allowed_orientations().clone(), poses }
    }
}

thread_local! {
    static BOUNDS: std::cell::RefCell<Vec<Option<Bounds>>> =
        std::cell::RefCell::new((0..64).map(|_| None).collect());
}

impl UniformBBoxSampler {
    pub fn new(sample_bbox: Rect, item: &Item, container_bbox: Rect) -> Option<Self> {
        if !super::quick() && !super::opt() {
            return Self::from_bounds(sample_bbox, container_bbox, Bounds::generate(item));
        }
        BOUNDS.with_borrow_mut(|cache| {
            let slot = &mut cache[item.idx() % 64];
            if slot.as_ref().is_none_or(|b| !std::sync::Arc::ptr_eq(&b.shape, item.shape_cd())
                || &b.orientations != item.allowed_orientations()) {
                *slot = Some(Bounds::new(item));
            }
            Self::from_bounds(sample_bbox, container_bbox, slot.as_ref().unwrap().poses.iter().copied())
        })
    }

    fn from_bounds(sample_bbox: Rect, container_bbox: Rect, bounds: impl Iterator<Item = (bool, f32, Rect)>) -> Option<Self> {

        let sample_x_range = sample_bbox.x_min..sample_bbox.x_max;
        let sample_y_range = sample_bbox.y_min..sample_bbox.y_max;

        // for each allowed pose, calculate the sample ranges (x and y)
        // where the item resides fully inside the container and is within the sample bounding box
        let pose_entries = bounds
            .filter_map(|(reflected, r, shape_bbox)| {

                //narrow the container range to account for the transformed shape
                let cont_x_range = (container_bbox.x_min - shape_bbox.x_min)..(container_bbox.x_max - shape_bbox.x_max);
                let cont_y_range = (container_bbox.y_min - shape_bbox.y_min)..(container_bbox.y_max - shape_bbox.y_max);

                //intersect with the sample bbox
                let x_range = intersect_range(&cont_x_range, &sample_x_range)?;
                let y_range = intersect_range(&cont_y_range, &sample_y_range)?;

                Some(PoseEntry { reflected, r, x_range, y_range })
            }).collect_vec();

        match pose_entries.is_empty() {
            true => None,
            false => Some(Self { pose_entries }),
        }
    }

    /// Try each feasible turn at the nearest in-bounds position to the current one.
    pub fn turns_near(&self, pose: DTransformation) -> impl Iterator<Item = DTransformation> + '_ {
        let (x, y) = pose.translation();
        self.pose_entries.iter().filter_map(move |entry| {
            let delta = normalize_rotation(entry.r - pose.rotation());
            if entry.reflected == pose.reflected && delta.min(2.0 * PI - delta) < 1e-5 {
                return None;
            }
            let xy = (x.clamp(entry.x_range.start, entry.x_range.end),
                      y.clamp(entry.y_range.start, entry.y_range.end));
            Some(DTransformation::new(entry.r, xy).with_reflection(entry.reflected))
        })
    }

    pub fn sample(&self, rng: &mut impl Rng) -> DTransformation {
        // randomly select a pose
        let entry = self.pose_entries.choose(rng).unwrap();

        // sample a random x and y value within the valid range
        let x_sample = sample_axis(&entry.x_range, rng);
        let y_sample = sample_axis(&entry.y_range, rng);

        DTransformation::new(entry.r, (x_sample, y_sample)).with_reflection(entry.reflected)
    }
}

/// The allowed `(reflected, rotation)` poses of an item, unreflected ones first.
/// Continuous rotation is represented by `ROT_N_SAMPLES` evenly spaced rotations.
pub fn allowed_poses(item: &Item) -> impl Iterator<Item = (bool, f32)> + '_ {
    let orientations = item.allowed_orientations();
    [(false, Some(orientations.rotations())), (true, orientations.rotations_after_reflection())]
        .into_iter()
        .filter_map(|(reflected, range)| Some((reflected, range?)))
        .flat_map(|(reflected, range)| {
            let rotations = match range {
                RotationRange::None => vec![0.0],
                RotationRange::Discrete(r) => r.clone(),
                RotationRange::Continuous => {
                    let step = (2.0 * PI) / ROT_N_SAMPLES as f32;
                    (0..ROT_N_SAMPLES).map(|i| i as f32 * step).collect_vec()
                }
            };
            rotations.into_iter().map(move |r| (reflected, r))
        })
}

// Equal endpoints describe one candidate coordinate. Collision checks still decide
// whether that candidate is a valid placement.
fn sample_axis(range: &Range<f32>, rng: &mut impl Rng) -> f32 {
    if range.start == range.end {
        range.start
    } else {
        rng.random_range(range.clone())
    }
}

fn intersect_range(a: &Range<f32>, b: &Range<f32>) -> Option<Range<f32>> {
    if [a, b].iter().any(|r| !r.start.is_finite() || !r.end.is_finite() || r.start > r.end) {
        return None;
    }
    let start = a.start.max(b.start);
    let end = a.end.min(b.end);
    (start <= end).then_some(start..end)
}

/// Converts a sample transformation to the closest feasible transformation. (for now just mapping rotation to the closest allowed one)
///
/// The reflection bit is kept when the item allows reflection, and the rotation is then mapped onto
/// the rotations allowed after reflection. It is dropped when the item does not allow reflection.
pub fn convert_sample_to_closest_feasible(dt: DTransformation, item: &Item) -> DTransformation {
    let orientations = item.allowed_orientations();
    let (reflected, rotations) = match (dt.reflected, orientations.rotations_after_reflection()) {
        (true, Some(after)) => (true, after),
        _ => (false, orientations.rotations()),
    };
    let feasible_rotation = match rotations {
        RotationRange::None => 0.0,
        RotationRange::Discrete(v) => {
            // find the closest rotation in the discrete set
            v.iter().min_by_key(|&&r| {
                // normalize_rotation returns [0, 2*PI), so compare both arcs.
                let norm_delta = normalize_rotation(dt.rotation() - r);
                OrderedFloat(norm_delta.min(2.0 * PI - norm_delta))
            }).cloned().unwrap()
        }
        RotationRange::Continuous => {
            // for continuous rotation, we can just use the sample rotation
            dt.rotation()
        }
    };
    DTransformation::new(feasible_rotation, dt.translation()).with_reflection(reflected)
}
