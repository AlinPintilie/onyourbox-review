fn main() {
    // Development builds start the engine from the repository's virtualenv.
    let manifest = std::env::var("CARGO_MANIFEST_DIR").unwrap();
    let dev = std::path::Path::new(&manifest).join("../../engine/.venv/bin/onyourbox-review");
    println!("cargo:rustc-env=ONYOURBOX_REVIEW_DEV_ENGINE={}", dev.display());
    println!("cargo:rerun-if-env-changed=ONYOURBOX_REVIEW_ENGINE");
    tauri_build::build()
}
