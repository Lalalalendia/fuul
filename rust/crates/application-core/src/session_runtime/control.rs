//! Session-scoped admission and cancellation signals.
use fuul_provider_core::transport::Cancellation;

#[derive(Clone, Default)]
pub struct SessionControl {
    drain: Cancellation,
    cancel: Cancellation,
}

impl SessionControl {
    /// Disallow new requests and claims; permit the currently running
    /// provider request to return and commit its paid result.
    pub fn drain(&self) {
        self.drain.cancel();
    }

    /// Explicit hard cancellation of active transport as well as admission.
    pub fn cancel(&self) {
        self.cancel.cancel();
        self.drain.cancel();
    }

    pub fn draining(&self) -> bool {
        self.drain.is_cancelled()
    }

    pub fn cancelled(&self) -> bool {
        self.cancel.is_cancelled()
    }

    pub fn drain_signal(&self) -> &Cancellation {
        &self.drain
    }

    pub fn cancel_signal(&self) -> &Cancellation {
        &self.cancel
    }
}
