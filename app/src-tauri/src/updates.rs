// Only the native shell downloads and verifies releases. The engine can request a
// check but never supplies a URL, a key or an installer.
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;
use tauri::{Manager, WebviewWindow};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons};
use tauri_plugin_updater::UpdaterExt;

static BUSY: AtomicBool = AtomicBool::new(false);

fn status(win: &WebviewWindow, state: &str, message: &str) {
    let _ = win.eval(format!(
        "window.reviewUpdate?.('{}', {})",
        state,
        super::json_string(message)
    ));
}

pub fn request(win: WebviewWindow, install: bool) {
    if BUSY.swap(true, Ordering::SeqCst) {
        return;
    }
    tauri::async_runtime::spawn(async move {
        if let Err(err) = update(&win, install).await {
            eprintln!("Update failed: {err}");
            status(&win, "error", "Update failed. Check your connection and try again. Install the app in Applications before updating.");
        }
        BUSY.store(false, Ordering::SeqCst);
    });
}

async fn update(win: &WebviewWindow, install: bool) -> tauri_plugin_updater::Result<()> {
    let updater = win
        .updater_builder()
        .timeout(Duration::from_secs(180))
        .build()?;
    let Some(update) = updater.check().await? else {
        status(win, "current", "You have the latest version.");
        return Ok(());
    };
    let message = format!("Version {} is available.", update.version);
    if !install {
        status(win, "available", &message);
        return Ok(());
    }
    if update.download_url.scheme() != "https"
        || update.download_url.host_str() != Some("github.com")
        || !update
            .download_url
            .path()
            .starts_with("/AlinPintilie/onyourbox-review/releases/download/")
    {
        status(
            win,
            "error",
            "Unexpected update location. Installation cancelled.",
        );
        return Ok(());
    }
    let approved = win
        .dialog()
        .message(format!(
            "{message} Save your work before restarting. Your reviews and settings will be kept."
        ))
        .title("Update OnYourBox Paper Review")
        .buttons(MessageDialogButtons::OkCancelCustom(
            "Install and restart".into(),
            "Later".into(),
        ))
        .blocking_show();
    if !approved {
        status(win, "available", &message);
        return Ok(());
    }
    status(
        win,
        "installing",
        "Downloading and verifying the signed update…",
    );
    update.download_and_install(|_, _| {}, || {}).await?;
    super::stop_engine(win.app_handle());
    win.app_handle().request_restart();
    Ok(())
}
