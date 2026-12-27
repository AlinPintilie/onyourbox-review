fn main() {
    // Development builds start the engine from the repository's virtualenv.
    let manifest = std::env::var("CARGO_MANIFEST_DIR").unwrap();
    let dev = std::path::Path::new(&manifest).join("../../engine/.venv/bin/tandem-review");
    println!("cargo:rustc-env=TANDEM_REVIEW_DEV_ENGINE={}", dev.display());
    println!("cargo:rerun-if-env-changed=TANDEM_REVIEW_ENGINE");
    tauri_build::build()
}
