//! Completion requires a new model turn and a stable, positively idle editor.
use serde::Deserialize;
use std::time::Duration;

#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Snapshot {
    pub url: String,
    pub model: String,
    pub users: usize,
    pub models: usize,
    pub text: String,
    pub running: bool,
    pub run_present: bool,
    pub run_ready: bool,
    pub completion: bool,
    pub blocked: bool,
    pub error: bool,
    pub alternatives: bool,
}

impl Snapshot {
    pub fn clean_chat(&self) -> bool {
        self.users == 0 && self.models == 0 && !self.running && self.run_present
    }

    pub fn healthy(&self) -> Result<(), String> {
        if self.blocked || self.error || self.alternatives {
            return Err("AI Studio requires review; no automatic continuation".into());
        }
        if self.users > 1 || self.models > 1 || self.text.len() > 1_000_000 {
            return Err("unexpected AI Studio turn count or size".into());
        }
        Ok(())
    }

    fn complete(&self) -> bool {
        self.users == 1
            && self.models == 1
            && !self.running
            && self.run_present
            && self.completion
            && !self.text.trim().is_empty()
    }
}

#[derive(Default)]
pub(super) struct Completion {
    candidate: String,
    since: Option<Duration>,
}

impl Completion {
    pub fn observe(
        &mut self,
        snapshot: &Snapshot,
        now: Duration,
    ) -> Result<Option<String>, String> {
        snapshot.healthy()?;
        if !snapshot.complete() {
            self.since = None;
            self.candidate.clear();
            return Ok(None);
        }
        if self.since.is_none() || self.candidate != snapshot.text {
            self.candidate.clone_from(&snapshot.text);
            self.since = Some(now);
            return Ok(None);
        }
        if now.saturating_sub(self.since.unwrap_or(now)) >= Duration::from_secs(4) {
            return Ok(Some(self.candidate.clone()));
        }
        Ok(None)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn snapshot() -> Snapshot {
        Snapshot {
            url: "https://aistudio.google.com/app/prompts/test".into(),
            model: "Gemini".into(),
            users: 1,
            models: 1,
            text: "Translation".into(),
            running: false,
            run_present: true,
            run_ready: true,
            completion: true,
            blocked: false,
            error: false,
            alternatives: false,
        }
    }

    #[test]
    fn only_a_new_idle_stable_answer_is_accepted() {
        let mut completion = Completion::default();
        let mut sample = snapshot();
        sample.running = true;
        assert!(completion
            .observe(&sample, Duration::from_secs(100))
            .unwrap()
            .is_none());
        sample.running = false;
        sample.run_ready = false;
        assert!(completion
            .observe(&sample, Duration::from_secs(101))
            .unwrap()
            .is_none());
        sample.text.push('!');
        assert!(completion
            .observe(&sample, Duration::from_secs(105))
            .unwrap()
            .is_none());
        assert_eq!(
            completion
                .observe(&sample, Duration::from_secs(109))
                .unwrap(),
            Some("Translation!".into())
        );
    }

    #[test]
    fn stale_partial_blocked_and_ambiguous_responses_never_complete() {
        for (users, models, running, ready, done) in [
            (0, 0, false, true, true),
            (1, 0, false, true, true),
            (1, 1, true, true, true),
            (1, 1, false, false, true),
            (1, 1, false, true, false),
        ] {
            let mut s = snapshot();
            s.users = users;
            s.models = models;
            s.running = running;
            s.run_present = ready;
            s.completion = done;
            let mut state = Completion::default();
            assert!(state.observe(&s, Duration::ZERO).unwrap().is_none());
            assert!(state
                .observe(&s, Duration::from_secs(1800))
                .unwrap()
                .is_none());
        }
        let mut s = snapshot();
        s.blocked = true;
        assert!(Completion::default().observe(&s, Duration::ZERO).is_err());
        s.blocked = false;
        s.alternatives = true;
        assert!(Completion::default().observe(&s, Duration::ZERO).is_err());
        s.alternatives = false;
        s.models = 2;
        assert!(Completion::default().observe(&s, Duration::ZERO).is_err());
    }
}
