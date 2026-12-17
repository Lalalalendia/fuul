//! Own exactly one asynchronously polled controller operation.
use super::super::controller::UpdateController;
use super::super::manifest::Version;
use super::super::trust::channel_ready;
use super::wire::{Command, Request, Response};
use std::future::{pending, poll_fn, Future};
use std::pin::Pin;
use std::task::Poll;

type Result<T> = std::result::Result<T, String>;
type Job = Pin<Box<dyn Future<Output = Result<()>>>>;

pub(super) struct Session {
    controller: UpdateController,
    current: Version,
    active: Option<Job>,
}

impl Session {
    pub(super) fn new(current: Version) -> Self {
        // The candidate does not claim an independently persisted rollback
        // witness. Production installation remains unavailable.
        Self {
            controller: UpdateController::new(current, current),
            current,
            active: None,
        }
    }

    async fn start(&mut self, mut job: Job) -> Result<()> {
        if self.active.is_some() {
            return Err("update operation already running".into());
        }
        // Poll once before replying: the controller must claim the operation
        // and publish its initial state before a following cancel can arrive.
        let result = poll_fn(|cx| {
            Poll::Ready(match job.as_mut().poll(cx) {
                Poll::Ready(result) => Some(result),
                Poll::Pending => None,
            })
        })
        .await;
        match result {
            Some(result) => result,
            None => {
                self.active = Some(job);
                Ok(())
            }
        }
    }

    pub(super) async fn poll_active(&mut self) -> Result<()> {
        match self.active.as_mut() {
            Some(job) => job.await,
            None => pending().await,
        }
    }

    pub(super) fn clear_active(&mut self) {
        self.active = None;
    }

    async fn perform(&mut self, op: Command) -> Result<()> {
        match op {
            Command::Status => Ok(()),
            Command::Check => {
                let controller = self.controller.clone();
                self.start(Box::pin(async move { controller.check().await }))
                    .await
            }
            Command::Download => {
                let controller = self.controller.clone();
                self.start(Box::pin(async move { controller.download().await }))
                    .await
            }
            Command::Cancel if self.controller.cancel() => Ok(()),
            Command::Cancel => Err("no cancellable update".into()),
            Command::Discard => self.controller.discard(),
            Command::PrepareRestart => {
                super::portable::ensure_supported()?;
                self.controller.prepare_restart_with(|package| {
                    super::portable::prepare_for_restart(package, self.current)
                })
            }
            Command::Close => {
                self.clear_active();
                Ok(())
            }
        }
    }

    pub(super) async fn dispatch(&mut self, request: Request) -> Response {
        let result = self.perform(request.op).await;
        Response::new(
            request,
            self.current,
            channel_ready(),
            self.controller.status(),
            result,
        )
    }
}

#[cfg(test)]
mod tests {
    use super::super::super::controller::UpdateStatus;
    use super::super::super::manifest::Version;
    use super::super::super::trust::VerifiedOffer;
    use super::{Command, Session};
    use std::future::pending;

    #[tokio::test]
    async fn session_claims_before_cancel_and_drops_abandoned_job() {
        let mut session = Session::new(Version::parse("0.1.0").unwrap());
        let controller = session.controller.clone();
        session
            .start(Box::pin(async move {
                controller
                    .check_with(pending::<Result<Option<VerifiedOffer>, String>>())
                    .await
            }))
            .await
            .unwrap();
        assert_eq!(session.controller.status(), UpdateStatus::Checking);
        assert!(session.perform(Command::Check).await.is_err());
        session.perform(Command::Cancel).await.unwrap();
        assert!(session.poll_active().await.is_err());
        session.clear_active();
        assert_eq!(session.controller.status(), UpdateStatus::Cancelled);
        let controller = session.controller.clone();
        session
            .start(Box::pin(async move {
                controller
                    .check_with(pending::<Result<Option<VerifiedOffer>, String>>())
                    .await
            }))
            .await
            .unwrap();
        session.perform(Command::Close).await.unwrap();
        assert_eq!(session.controller.status(), UpdateStatus::Cancelled);
    }
}
