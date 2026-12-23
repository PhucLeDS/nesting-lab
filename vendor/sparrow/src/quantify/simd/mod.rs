use crate::quantify::calc_shape_penalty;
use crate::quantify::simd::circles_soa::CirclesSoA;
use crate::quantify::simd::overlap_proxy_simd::poles_overlap_area_proxy_simd_bounded;
use jagua_rs::geometry::primitives::SPolygon;
use std::f32::consts::PI;

pub mod circles_soa;
pub mod overlap_proxy_simd;

/// Quantifies a collision between two simple polygons using SIMD.
/// Mirrors the functionality of `quantify_collision_poly_poly` but leverages SIMD instructions.
#[inline(always)]
pub fn quantify_collision_poly_poly_simd(s1: &SPolygon, s2: &SPolygon, poles2: &CirclesSoA, epsilon_ratio: f32) -> f32 {
    quantify_collision_poly_poly_simd_bounded(s1, s2, poles2, f32::INFINITY, epsilon_ratio).unwrap()
}

#[inline(always)]
pub fn quantify_collision_poly_poly_simd_bounded(
    s1: &SPolygon,
    s2: &SPolygon,
    poles2: &CirclesSoA,
    max_loss: f32,
    epsilon_ratio: f32,
) -> Option<f32> {
    let epsilon = f32::max(s1.diameter(), s2.diameter()) * epsilon_ratio;
    let epsilon_sq = epsilon * epsilon;
    let penalty = calc_shape_penalty(s1, s2);
    let max_unscaled_overlap = {
        let max_sqrt_proxy = max_loss / penalty;
        let overlap = (max_sqrt_proxy * max_sqrt_proxy - epsilon_sq) / PI;
        if overlap < 0.0 {
            return None;
        }
        overlap
    };

    let overlap_proxy = poles_overlap_area_proxy_simd_bounded(
        s1.surrogate(),
        s2.surrogate(),
        epsilon,
        poles2,
        max_unscaled_overlap,
    )? + epsilon_sq;

    Some(overlap_proxy.sqrt() * penalty)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::DEFAULT_SPARROW_CONFIG;
    use crate::consts::OVERLAP_PROXY_EPSILON_DIAM_RATIO;
    use crate::quantify::quantify_collision_poly_poly;
    use jagua_rs::geometry::primitives::Point;

    fn square(x: f32) -> SPolygon {
        let corners = [(x, 0.), (x + 100., 0.), (x + 100., 100.), (x, 100.)];
        let mut s = SPolygon::new(corners.map(|(x, y)| Point(x, y)).to_vec()).unwrap();
        s.generate_surrogate(DEFAULT_SPARROW_CONFIG.cde_config.item_surrogate_config).unwrap();
        s
    }

    #[test]
    fn both_versions_use_the_given_epsilon() {
        let (a, b) = (square(0.), square(99.5));
        let mut poles = CirclesSoA::new();
        poles.load(&b.surrogate().poles);
        let [own, half] = [OVERLAP_PROXY_EPSILON_DIAM_RATIO, 0.005].map(|ratio| {
            let scalar = quantify_collision_poly_poly(&a, &b, ratio);
            let simd = quantify_collision_poly_poly_simd(&a, &b, &poles, ratio);
            assert!((scalar - simd).abs() < 1e-3 * scalar, "{scalar} {simd}");
            simd
        });
        // Less smoothing leaves less loss on a pair that hardly touches.
        assert!(half < 0.9 * own, "{half} {own}");
    }
}
