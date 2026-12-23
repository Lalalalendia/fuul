//! Pure SOURCE-002 candidate. No I/O, browser, clock, globals, or persistent state.
//! The caller owns a batch-local health registry and supplies timestamps and fingerprints.

pub mod advertising;
pub mod book_text;
pub mod boosty;
pub mod chapter_context;
pub mod chapter_context_wire;
pub mod chapter_exchange;
pub mod chapter_numbers;
pub mod chapter_order;
pub mod chapter_pipeline;
mod chapter_postprocess;
pub mod chapter_split;
mod coverage_checkpoint;
mod coverage_model;
mod coverage_provenance;
mod coverage_repair;
mod coverage_response;
mod coverage_wire;
pub mod database_source;
pub mod debt_prompt;
pub mod debt_response;
pub mod emergency_chunk;
pub mod epub_batch;
pub mod epub_export;
pub mod epub_import;
pub mod epub_update;
pub mod erolate_match;
mod exchange_common;
mod exchange_docx;
mod exchange_docx_plan;
mod exchange_zip;
pub mod file_identity;
pub mod glossary_batch;
pub mod glossary_discovery;
pub mod glossary_enforcement;
pub mod glossary_matcher;
pub mod glossary_reference;
mod html_dom;
mod html_markers;
mod html_media;
mod html_slots;
pub mod primary_debts;
pub use reader_page::toc::profile_reader;
pub mod publication_gate;
pub mod publish_text;
pub mod quality;
mod quality_chapter;
mod quality_common;
mod quality_project;
pub mod raw_text;
pub mod reader_page;
pub mod ready_translation;
pub mod request_budget;
pub mod rulate_snapshot;
pub mod semantic_ledger;
pub mod source_monitor;
pub mod source_snapshot;
mod text_units;
mod text_whitespace;
pub mod translation_atoms;
pub mod translation_context;
pub mod translation_coverage;
pub mod translation_prompt;
pub mod translation_render;
pub mod translation_salvage;
mod translation_unicode;
pub mod txt_markers;
pub mod txt_structure;

use std::collections::HashMap;

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct DomainOpenState {
    pub consecutive_failures: u64,
    pub successes: u64,
    pub blocked: bool,
}

#[derive(Debug)]
pub struct DomainOpenHealth {
    threshold: u64,
    states: HashMap<String, DomainOpenState>,
}

impl Default for DomainOpenHealth {
    fn default() -> Self {
        Self::new(5)
    }
}

impl DomainOpenHealth {
    pub fn new(threshold: i64) -> Self {
        let threshold = if threshold == 0 { 5 } else { threshold.max(1) };
        Self {
            threshold: threshold as u64,
            states: HashMap::new(),
        }
    }

    /// Python str.strip also includes the four information separators.
    /// Remove one www. prefix, not every prefix; no URL parsing or IDNA conversion.
    pub fn normalize_domain(domain: &str) -> String {
        let lower = domain
            .trim_matches(|ch: char| ch.is_whitespace() || ('\u{001c}'..='\u{001f}').contains(&ch))
            .to_lowercase();
        lower.strip_prefix("www.").unwrap_or(&lower).to_owned()
    }

    fn state_mut(&mut self, domain: &str) -> &mut DomainOpenState {
        self.states
            .entry(Self::normalize_domain(domain))
            .or_default()
    }

    pub fn state(&mut self, domain: &str) -> DomainOpenState {
        *self.state_mut(domain)
    }

    pub fn is_blocked(&mut self, domain: &str) -> bool {
        self.state(domain).blocked
    }

    pub fn record_success(&mut self, domain: &str) -> DomainOpenState {
        let st = self.state_mut(domain);
        st.successes = st
            .successes
            .checked_add(1)
            .expect("success counter overflow");
        st.consecutive_failures = 0;
        st.blocked = false;
        *st
    }

    pub fn record_open_failure(&mut self, domain: &str) -> DomainOpenState {
        let threshold = self.threshold;
        let st = self.state_mut(domain);
        st.consecutive_failures = st
            .consecutive_failures
            .checked_add(1)
            .expect("failure counter overflow");
        if st.consecutive_failures >= threshold {
            st.blocked = true;
        }
        *st
    }
}

const NETWORK_ERROR_MARKERS: &[&str] = &[
    "chrome-error://chromewebdata",
    "err_name_not_resolved",
    "dns_probe_finished_nxdomain",
    "err_connection_timed_out",
    "err_connection_refused",
    "err_connection_reset",
    "err_address_unreachable",
    "err_internet_disconnected",
    "err_proxy_connection_failed",
    "err_network_changed",
    "err_tunnel_connection_failed",
];

/// Order is part of the Python contract. URL and HTML are separated by a newline.
pub fn detect_browser_network_error(page_url: &str, html_text: &str) -> &'static str {
    let haystack = format!("{page_url}\n{html_text}").to_lowercase();
    NETWORK_ERROR_MARKERS
        .iter()
        .copied()
        .find(|marker| haystack.contains(marker))
        .unwrap_or("")
}

#[derive(Debug)]
pub struct PageActivityWatchdog<T> {
    stall_timeout_sec: f64,
    last: Option<(T, f64)>,
}

impl<T: PartialEq> PageActivityWatchdog<T> {
    pub fn new(stall_timeout_sec: f64) -> Self {
        let timeout = if stall_timeout_sec == 0.0 {
            10.0
        } else {
            stall_timeout_sec
        };
        Self {
            stall_timeout_sec: timeout.max(1.0),
            last: None,
        }
    }

    /// Return whether the same signature has persisted for at least the timeout.
    /// Backward time is not silently rewritten; the caller owns the time source.
    pub fn observe(&mut self, signature: T, now: f64) -> bool {
        if let Some((previous, changed_at)) = &self.last {
            if previous == &signature {
                return now - changed_at >= self.stall_timeout_sec;
            }
        }
        self.last = Some((signature, now));
        false
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn threshold_boundary_alias_and_success_reset() {
        let mut h = DomainOpenHealth::default();
        for n in 1..5 {
            let state = h.record_open_failure(" WWW.EXAMPLE.test ");
            assert_eq!(state.consecutive_failures, n);
            assert!(!state.blocked);
        }
        assert!(h.record_open_failure("example.test").blocked);
        assert!(h.is_blocked("www.example.test"));
        assert!(!h.is_blocked("another.test"));
        assert_eq!(
            h.record_success("EXAMPLE.TEST"),
            DomainOpenState {
                consecutive_failures: 0,
                successes: 1,
                blocked: false
            }
        );
        assert!(!h.record_open_failure("example.test").blocked);
    }

    #[test]
    fn separate_instances_do_not_share_domain_state() {
        let mut old = DomainOpenHealth::new(1);
        assert!(old.record_open_failure("example.test").blocked);
        assert!(!DomainOpenHealth::new(1).is_blocked("example.test"));
    }

    #[test]
    fn threshold_zero_defaults_and_negative_floors() {
        assert!(
            !DomainOpenHealth::new(0)
                .record_open_failure("example.test")
                .blocked
        );
        assert!(
            DomainOpenHealth::new(-1)
                .record_open_failure("example.test")
                .blocked
        );
    }

    #[test]
    fn domain_normalization_keeps_one_prefix_rule() {
        assert_eq!(
            DomainOpenHealth::normalize_domain("www.www.Example.test"),
            "www.example.test"
        );
        assert_eq!(
            DomainOpenHealth::normalize_domain("\u{001c}WWW.Example.test\u{001f}"),
            "example.test"
        );
        assert_eq!(DomainOpenHealth::normalize_domain(" www. "), "");
    }

    #[test]
    fn watchdog_boundary_reset_and_none_signature() {
        let mut w = PageActivityWatchdog::new(10.0);
        assert!(!w.observe(None::<u32>, 0.0));
        assert!(!w.observe(None, 9.99));
        assert!(w.observe(None, 10.0));
        assert!(!w.observe(Some(42), 10.0));
        assert!(!w.observe(Some(42), 19.99));
        assert!(w.observe(Some(42), 20.0));
        assert!(!w.observe(Some(42), 5.0));
    }

    #[test]
    fn marker_priority_case_and_url_html_boundary() {
        assert_eq!(
            detect_browser_network_error("ERR_CONNECTION_REFUSED", "Ошибка ERR_NAME_NOT_RESOLVED"),
            "err_name_not_resolved"
        );
        assert_eq!(
            detect_browser_network_error("err_name_not_", "resolved"),
            ""
        );
        assert_eq!(
            detect_browser_network_error("https://example.test", "Обычная страница"),
            ""
        );
    }
}
