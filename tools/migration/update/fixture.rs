//! Minimal native executable fixture, not the FUUL GUI.
fn main() {
    if std::env::args().nth(1).as_deref() != Some("--fixture-health") {
        std::process::exit(2);
    }
    if cfg!(fixture_bad) {
        std::process::exit(3);
    }
    let version = if cfg!(fixture_v2) { "0.2.0" } else { "0.1.0" };
    println!("FUUL fixture {version}");
}
