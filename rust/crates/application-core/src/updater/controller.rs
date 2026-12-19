//! Nonblocking updater controller for the native desktop bridge.
//! The caller runs async operations on its worker runtime, not the GUI thread.
use super::manifest::Version;
use super::transport;
use super::trust::{VerifiedOffer, VerifiedPackage};
use std::future::Future;
use std::sync::{Arc, Mutex, MutexGuard};
use tokio::sync::oneshot;

type Result<T> = std::result::Result<T, String>;
type Progress = Box<dyn FnMut(u64, u64) + Send>;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum UpdateStatus {
    Idle,
    Checking,
    Latest,
    Available {
        version: Version,
        bytes: u64,
    },
    Downloading {
        version: Version,
        done: u64,
        total: u64,
    },
    Cancelling,
    Cancelled,
    Ready {
        version: Version,
    },
    PackageClaimed {
        version: Version,
    },
    Failed(String),
}

struct State {
    status: UpdateStatus,
    offer: Option<VerifiedOffer>,
    package: Option<VerifiedPackage>,
    cancel: Option<oneshot::Sender<()>>,
}

impl State {
    fn new() -> Self {
        Self {
            status: UpdateStatus::Idle,
            offer: None,
            package: None,
            cancel: None,
        }
    }

    fn clear_payloads(&mut self) {
        self.offer = None;
        self.package = None;
    }
}

fn lock(state: &Mutex<State>) -> MutexGuard<'_, State> {
    state.lock().unwrap_or_else(|poison| poison.into_inner())
}

#[derive(Clone)]
pub struct UpdateController {
    state: Arc<Mutex<State>>,
    current: Version,
    floor: Version,
}

impl UpdateController {
    pub fn new(current: Version, floor: Version) -> Self {
        Self {
            state: Arc::new(Mutex::new(State::new())),
            current,
            floor,
        }
    }

    pub fn status(&self) -> UpdateStatus {
        lock(&self.state).status.clone()
    }

    /// The public transport still fails closed before network access until
    /// a dedicated FUUL publisher key is approved.
    pub async fn check(&self) -> Result<()> {
        self.check_with(transport::check(self.current, self.floor))
            .await
    }

    pub async fn download(&self) -> Result<()> {
        self.download_with(|offer, progress| transport::download(offer, progress))
            .await
    }

    /// Cancellation wins if requested before result publication.
    /// No mutex is held across an await and no partial package is retained.
    pub fn cancel(&self) -> bool {
        let mut state = lock(&self.state);
        let Some(sender) = state.cancel.take() else {
            return false;
        };
        state.status = UpdateStatus::Cancelling;
        let _ = sender.send(());
        true
    }

    /// Explicitly discard an offer or verified download before a fresh check.
    pub fn discard(&self) -> Result<()> {
        let mut state = lock(&self.state);
        if !matches!(
            state.status,
            UpdateStatus::Available { .. } | UpdateStatus::Ready { .. }
        ) {
            return Err("no discardable update".into());
        }
        state.clear_payloads();
        state.status = UpdateStatus::Idle;
        Ok(())
    }

    /// One-time transfer of a sealed package to a future installer boundary.
    /// Claiming is NOT installation, restart, or confirmation.
    pub fn claim_package(&self) -> Result<VerifiedPackage> {
        let mut state = lock(&self.state);
        let UpdateStatus::Ready { version } = state.status else {
            return Err("no verified update package ready".into());
        };
        let package = state.package.take().ok_or("missing ready package")?;
        state.status = UpdateStatus::PackageClaimed { version };
        Ok(package)
    }

    /// Stage the sealed package synchronously on the updater worker. If
    /// writing the candidate fails, retain Ready and the exact verified
    /// bytes for retry, rather than reporting a successful package claim.
    pub(super) fn prepare_restart_with(
        &self,
        prepare: impl FnOnce(&VerifiedPackage) -> Result<()>,
    ) -> Result<()> {
        let mut state = lock(&self.state);
        let UpdateStatus::Ready { version } = state.status else {
            return Err("no verified update package ready".into());
        };
        prepare(state.package.as_ref().ok_or("missing ready package")?)?;
        state.clear_payloads();
        state.status = UpdateStatus::PackageClaimed { version };
        Ok(())
    }

    pub(super) async fn check_with<F>(&self, future: F) -> Result<()>
    where
        F: Future<Output = Result<Option<VerifiedOffer>>>,
    {
        let mut operation = {
            let mut state = lock(&self.state);
            if !matches!(
                state.status,
                UpdateStatus::Idle
                    | UpdateStatus::Latest
                    | UpdateStatus::Failed(_)
                    | UpdateStatus::Cancelled
            ) {
                return Err("update operation already owns controller".into());
            }
            Operation::begin(&self.state, &mut state, UpdateStatus::Checking)
        };
        let result = operation.run(future).await.map(|offer| match offer {
            Some(offer) => Completion::Offer(offer),
            None => Completion::Latest,
        });
        operation.complete(result)
    }

    pub(super) async fn download_with<F, Fut>(&self, fetch: F) -> Result<()>
    where
        F: FnOnce(VerifiedOffer, Progress) -> Fut,
        Fut: Future<Output = Result<VerifiedPackage>>,
    {
        let (mut operation, offer) = {
            let mut state = lock(&self.state);
            if !matches!(state.status, UpdateStatus::Available { .. }) {
                return Err("no authenticated offer available".into());
            }
            let offer = state.offer.take().ok_or("missing authenticated offer")?;
            let status = UpdateStatus::Downloading {
                version: offer.version(),
                done: 0,
                total: offer.size(),
            };
            (Operation::begin(&self.state, &mut state, status), offer)
        };
        let shared = Arc::clone(&self.state);
        let progress: Progress = Box::new(move |done, total| {
            let mut state = lock(&shared);
            if let UpdateStatus::Downloading {
                done: previous,
                total: expected,
                ..
            } = &mut state.status
            {
                if total == *expected && done >= *previous && done <= total {
                    *previous = done;
                }
            }
        });
        let result = operation
            .run(fetch(offer, progress))
            .await
            .map(Completion::Package);
        operation.complete(result)
    }
}

enum Completion {
    Latest,
    Offer(VerifiedOffer),
    Package(VerifiedPackage),
}

impl Completion {
    fn publish(self, state: &mut State) {
        state.clear_payloads();
        state.status = match self {
            Self::Latest => UpdateStatus::Latest,
            Self::Offer(offer) => {
                let status = UpdateStatus::Available {
                    version: offer.version(),
                    bytes: offer.size(),
                };
                state.offer = Some(offer);
                status
            }
            Self::Package(package) => {
                let version = package.offer().version();
                state.package = Some(package);
                UpdateStatus::Ready { version }
            }
        };
    }
}

struct Operation {
    state: Arc<Mutex<State>>,
    cancel: oneshot::Receiver<()>,
    active: bool,
}

impl Operation {
    fn begin(shared: &Arc<Mutex<State>>, state: &mut State, status: UpdateStatus) -> Self {
        let (sender, cancel) = oneshot::channel();
        state.clear_payloads();
        state.cancel = Some(sender);
        state.status = status;
        Self {
            state: Arc::clone(shared),
            cancel,
            active: true,
        }
    }

    async fn run<T>(&mut self, future: impl Future<Output = Result<T>>) -> Result<T> {
        tokio::select! {
            biased;
            _ = &mut self.cancel => Err("update cancelled".into()),
            result = future => result,
        }
    }

    fn complete(mut self, result: Result<Completion>) -> Result<()> {
        let mut state = lock(&self.state);
        state.cancel = None;
        self.active = false;
        if state.status == UpdateStatus::Cancelling {
            state.clear_payloads();
            state.status = UpdateStatus::Cancelled;
            return Err("update cancelled".into());
        }
        match result {
            Ok(completion) => {
                completion.publish(&mut state);
                Ok(())
            }
            Err(error) => {
                state.clear_payloads();
                state.status = UpdateStatus::Failed(error.clone());
                Err(error)
            }
        }
    }
}

impl Drop for Operation {
    fn drop(&mut self) {
        if self.active {
            let mut state = lock(&self.state);
            state.cancel = None;
            state.clear_payloads();
            state.status = UpdateStatus::Cancelled;
        }
    }
}
