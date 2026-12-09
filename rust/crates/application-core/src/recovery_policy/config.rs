//! Original policy configuration and ordered trigger selection.
use serde_json::Value;

pub(super) struct Config {
    pub enabled: bool,
    high: i64,
    low: i64,
    interval: i64,
    age: f64,
    ratio: f64,
    max_packs: i64,
}

impl Config {
    pub(super) fn new(value: &Value) -> Self {
        let integer =
            |key: &str, default| value.get(key).map_or(default, |v| v.as_i64().unwrap_or(0));
        let number = |key: &str, default| {
            value
                .get(key)
                .map_or(default, |v| v.as_f64().unwrap_or(0.0))
        };
        let high = match integer("high_water", 240) {
            0 => 240,
            n => n.max(1),
        };
        let low = integer("low_water", 60).max(0);
        Self {
            enabled: value["enabled"] == true,
            high,
            low: if low >= high { high / 4 } else { low },
            interval: integer("translation_interval", 75).max(0),
            age: number("max_age_seconds", 1800.0).max(0.0),
            ratio: number("rpd_ratio", 0.15).clamp(0.0, 1.0),
            max_packs: integer("max_packs", 12).max(1),
        }
    }

    pub(super) fn trigger(&self, pending: i64, progress: i64, age: f64) -> Option<(String, i64)> {
        if pending >= self.high {
            Some((format!("high-water {pending}>={}", self.high), self.low))
        } else if self.interval > 0 && progress >= self.interval {
            Some((format!("{progress} translated chapters since recovery"), 0))
        } else if self.age > 0.0 && age >= self.age {
            Some((format!("oldest debt {}s", age as i64), 0))
        } else {
            None
        }
    }

    pub(super) fn budget(&self, remaining: Option<i64>) -> i64 {
        let available = remaining.unwrap_or(0).max(0);
        let ratio_budget = if available > 0 {
            (available as f64 * self.ratio).ceil() as i64
        } else {
            1
        };
        ratio_budget.clamp(1, self.max_packs)
    }
}
