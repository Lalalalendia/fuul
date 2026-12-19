//! Real signed offers and packages with deterministic, local async transport.
use super::super::controller::{UpdateController, UpdateStatus};
use super::super::trust::{test_package_message, verify_package, VerifiedOffer, VerifiedPackage};
use super::{fixture, key, offer, public, ver, zip};
use ring::signature::Ed25519KeyPair;
use std::future::pending;
use tokio::sync::oneshot;

fn controller() -> UpdateController {
    UpdateController::new(ver("0.1.0"), ver("0.1.0"))
}

fn signed() -> (Ed25519KeyPair, VerifiedOffer, Vec<u8>) {
    let signer = key();
    let files: &[(&str, &[u8])] = &[("fuul.exe", b"fixture-v2")];
    let bytes = zip(files);
    let raw = serde_json::to_vec(&fixture(files, &bytes)).unwrap();
    let offer = offer(&signer, &raw).unwrap();
    (signer, offer, bytes)
}

#[tokio::test]
async fn controller_publishes_progress_and_claims_verified_package_once() {
    let controller = controller();
    assert_eq!(controller.status(), UpdateStatus::Idle);
    let (signer, offer, bytes) = signed();
    let size = offer.size();
    let version = offer.version();
    controller
        .check_with(async { Ok(Some(offer)) })
        .await
        .unwrap();
    assert_eq!(
        controller.status(),
        UpdateStatus::Available {
            version,
            bytes: size
        }
    );
    assert!(controller.check_with(async { Ok(None) }).await.is_err());
    let observe = controller.clone();
    controller
        .download_with(move |offer, mut progress| async move {
            progress(size / 2, size);
            assert_eq!(
                observe.status(),
                UpdateStatus::Downloading {
                    version,
                    done: size / 2,
                    total: size,
                }
            );
            progress(0, size);
            progress(size + 1, size);
            progress(size, size + 1);
            assert_eq!(
                observe.status(),
                UpdateStatus::Downloading {
                    version,
                    done: size / 2,
                    total: size,
                }
            );
            progress(size, size);
            let signature = signer.sign(&test_package_message(&offer));
            verify_package(&public(&signer), offer, signature.as_ref(), bytes)
        })
        .await
        .unwrap();
    assert_eq!(controller.status(), UpdateStatus::Ready { version });
    let package = controller.claim_package().unwrap();
    assert_eq!(package.offer().version(), version);
    assert_eq!(
        controller.status(),
        UpdateStatus::PackageClaimed { version }
    );
    assert!(controller.claim_package().is_err());
    assert!(controller.discard().is_err());
    println!("PASS controller progress and single sealed package claim");
}

#[tokio::test]
async fn controller_cancel_check_and_retry() {
    let controller = controller();
    let (started, wait) = oneshot::channel();
    let worker = controller.clone();
    let task = tokio::spawn(async move {
        worker
            .check_with(async {
                let _ = started.send(());
                pending::<Result<Option<VerifiedOffer>, String>>().await
            })
            .await
    });
    wait.await.unwrap();
    assert_eq!(controller.status(), UpdateStatus::Checking);
    assert!(controller.check_with(async { Ok(None) }).await.is_err());
    assert!(controller.cancel());
    assert!(!controller.cancel());
    assert!(task.await.unwrap().is_err());
    assert_eq!(controller.status(), UpdateStatus::Cancelled);
    controller.check_with(async { Ok(None) }).await.unwrap();
    assert_eq!(controller.status(), UpdateStatus::Latest);
    println!("PASS controller check cancellation and fresh retry");
}

#[tokio::test]
async fn controller_cancel_download_and_abort_worker() {
    let controller = controller();
    let (_, offer, _) = signed();
    controller
        .check_with(async { Ok(Some(offer)) })
        .await
        .unwrap();
    let (started, wait) = oneshot::channel();
    let worker = controller.clone();
    let task = tokio::spawn(async move {
        worker
            .download_with(move |offer, mut progress| async move {
                progress(1, offer.size());
                let _ = started.send(());
                pending::<Result<VerifiedPackage, String>>().await
            })
            .await
    });
    wait.await.unwrap();
    assert!(matches!(
        controller.status(),
        UpdateStatus::Downloading { done: 1, .. }
    ));
    assert!(controller.cancel());
    assert!(task.await.unwrap().is_err());
    assert_eq!(controller.status(), UpdateStatus::Cancelled);
    assert!(controller.claim_package().is_err());

    let worker = controller.clone();
    let (started, wait) = oneshot::channel();
    let task = tokio::spawn(async move {
        worker
            .check_with(async {
                let _ = started.send(());
                pending::<Result<Option<VerifiedOffer>, String>>().await
            })
            .await
    });
    wait.await.unwrap();
    task.abort();
    assert!(task.await.unwrap_err().is_cancelled());
    assert_eq!(controller.status(), UpdateStatus::Cancelled);
    assert!(!controller.cancel());
    println!("PASS controller download cancellation and abandoned worker recovery");
}

#[tokio::test]
async fn controller_failure_discard_and_inactive_production_channel() {
    let controller = controller();
    assert!(controller.check().await.is_err());
    assert!(matches!(controller.status(), UpdateStatus::Failed(_)));
    let (_, offer, _) = signed();
    controller
        .check_with(async { Ok(Some(offer)) })
        .await
        .unwrap();
    controller.discard().unwrap();
    assert_eq!(controller.status(), UpdateStatus::Idle);
    let (_, offer, _) = signed();
    controller
        .check_with(async { Ok(Some(offer)) })
        .await
        .unwrap();
    assert!(controller
        .download_with(|_, _| async { Err("fixture network failed".into()) })
        .await
        .is_err());
    assert!(matches!(controller.status(), UpdateStatus::Failed(_)));
    assert!(controller.claim_package().is_err());
}

#[tokio::test]
async fn failed_restart_preparation_keeps_verified_package_for_retry() {
    let controller = controller();
    let (signer, offer, bytes) = signed();
    let version = offer.version();
    let digest = offer.sha256().to_owned();
    controller
        .check_with(async { Ok(Some(offer)) })
        .await
        .unwrap();
    controller
        .download_with(move |offer, _| async move {
            let signature = signer.sign(&test_package_message(&offer));
            verify_package(&public(&signer), offer, signature.as_ref(), bytes)
        })
        .await
        .unwrap();
    assert!(controller
        .prepare_restart_with(|package| {
            assert_eq!(package.offer().sha256(), digest);
            Err("fixture disk full".into())
        })
        .is_err());
    assert_eq!(controller.status(), UpdateStatus::Ready { version });
    controller
        .prepare_restart_with(|package| {
            assert_eq!(package.offer().sha256(), digest);
            Ok(())
        })
        .unwrap();
    assert_eq!(
        controller.status(),
        UpdateStatus::PackageClaimed { version }
    );
    assert!(controller.prepare_restart_with(|_| Ok(())).is_err());
    println!("PASS failed stage preserves sealed package and retries without download");
}
