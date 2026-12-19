//! Fixed first-party HTTPS discovery and bounded downloads. No update is
//! offered or downloaded before separate stable-channel activation.
use super::manifest::{Platform, Version, MAX_MANIFEST, MAX_PACKAGE};
use super::trust::{
    admit, channel_ready, verify_package, VerifiedOffer, VerifiedPackage, PUBLISHER_KEY,
};
use reqwest::{redirect::Policy, Client, Response, StatusCode};
use std::time::Duration;

type Result<T> = std::result::Result<T, String>;

const LATEST: &str = "https://github.com/Lalalalendia/fuul/releases/latest/download/latest.json";

fn client() -> Result<Client> {
    Client::builder()
        .https_only(true)
        .redirect(Policy::custom(|attempt| {
            let url = attempt.url();
            let allowed = matches!(
                url.host_str(),
                Some(
                    "github.com"
                        | "release-assets.githubusercontent.com"
                        | "objects.githubusercontent.com"
                )
            );
            if !allowed
                || url.scheme() != "https"
                || !url.username().is_empty()
                || url.password().is_some()
                || attempt.previous().len() >= 5
            {
                attempt.error("release redirect outside approved HTTPS hosts")
            } else {
                attempt.follow()
            }
        }))
        .no_gzip()
        .no_deflate()
        .connect_timeout(Duration::from_secs(15))
        .timeout(Duration::from_secs(600))
        .build()
        .map_err(|error| error.to_string())
}

async fn get(client: &Client, url: &str) -> Result<Response> {
    let response = client
        .get(url)
        .header(reqwest::header::ACCEPT_ENCODING, "identity")
        .send()
        .await
        .map_err(|_| "release download request failed")?;
    if response.status() != StatusCode::OK {
        return Err(format!("release server status {}", response.status()));
    }
    Ok(response)
}

fn append(bytes: &mut Vec<u8>, chunk: &[u8], cap: u64) -> Result<()> {
    let size = (bytes.len() as u64)
        .checked_add(chunk.len() as u64)
        .ok_or("release size overflow")?;
    if size > cap {
        return Err("release stream exceeds signed budget".into());
    }
    // Reserve only bounded increments, never the entire reported size.
    bytes
        .try_reserve_exact(chunk.len())
        .map_err(|_| "cannot reserve release buffer")?;
    bytes.extend_from_slice(chunk);
    Ok(())
}

async fn bounded(
    mut response: Response,
    cap: u64,
    exact: bool,
    mut progress: impl FnMut(u64, u64),
) -> Result<Vec<u8>> {
    if cap == 0 || cap > MAX_PACKAGE {
        return Err("release size budget outside limits".into());
    }
    if response
        .content_length()
        .is_some_and(|size| size > cap || (exact && size != cap))
    {
        return Err("release Content-Length conflicts with budget".into());
    }
    let mut bytes = Vec::new();
    while let Some(chunk) = response
        .chunk()
        .await
        .map_err(|_| "release stream failed")?
    {
        append(&mut bytes, &chunk, cap)?;
        progress(bytes.len() as u64, cap);
    }
    if bytes.is_empty() || (exact && bytes.len() as u64 != cap) {
        return Err("empty or incomplete release stream".into());
    }
    Ok(bytes)
}

fn authority() -> Result<(&'static [u8; 32], Platform)> {
    let key = PUBLISHER_KEY
        .as_ref()
        .ok_or("HOLD: FUUL publisher key not provisioned")?;
    let platform = Platform::native().ok_or("unsupported update platform")?;
    if !channel_ready() {
        return Err("HOLD: FUUL stable channel not activated".into());
    }
    Ok((key, platform))
}

/// The current version and persisted trusted floor are supplied by the
/// future installed launcher. A caller-provided floor is not yet a durable
/// anti-rollback witness. Production calls fail closed before any network
/// operation until the independent publisher is pinned and the stable
/// channel is separately enabled.
pub async fn check(current: Version, floor: Version) -> Result<Option<VerifiedOffer>> {
    let (key, platform) = authority()?;
    let client = client()?;
    let manifest = bounded(get(&client, LATEST).await?, MAX_MANIFEST, false, |_, _| {}).await?;
    let signature = bounded(
        get(&client, &format!("{LATEST}.sig")).await?,
        64,
        true,
        |_, _| {},
    )
    .await?;
    admit(key, &manifest, &signature, current, floor, platform)
}

/// Accept only a previously authenticated offer, not arbitrary URLs or
/// payloads. The same pinned FUUL public key authenticates the archive.
pub async fn download(
    offer: VerifiedOffer,
    progress: impl FnMut(u64, u64),
) -> Result<VerifiedPackage> {
    let (key, platform) = authority()?;
    if offer.platform() != platform {
        return Err("signed offer is for another platform".into());
    }
    let client = client()?;
    let url = offer.url();
    let signature = bounded(
        get(&client, &format!("{url}.sig")).await?,
        64,
        true,
        |_, _| {},
    )
    .await?;
    let bytes = bounded(get(&client, &url).await?, offer.size(), true, progress).await?;
    verify_package(key, offer, &signature, bytes)
}

#[cfg(test)]
mod tests {
    use super::{append, authority};

    #[test]
    fn channel_authority_matches_explicit_build_mode() {
        assert_eq!(authority().is_ok(), super::channel_ready());
    }

    #[test]
    fn stream_budget_rejects_growth_without_mutation() {
        let mut data = vec![1, 2];
        append(&mut data, &[3], 3).unwrap();
        assert!(append(&mut data, &[4], 3).is_err());
        assert_eq!(data, [1, 2, 3]);
    }
}
