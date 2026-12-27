// OnYourBox Paper Review desktop shell.
//
// Starts the review engine (`onyourbox-review serve`) as a child process, waits for its
// "ONYOURBOX_REVIEW_READY <url>" line and points the window at that local URL. The engine listens on
// 127.0.0.1 with a per-session token; it stops when this app quits (and, as a safety net, when its
// stdin closes, e.g. after a crash of the shell).
//
// Engine lookup order:
//   1. ONYOURBOX_REVIEW_ENGINE (path to the `onyourbox-review` executable)
//   2. the bundled engine: <Resources>/engine/onyourbox-review (PyInstaller build, M4)
//   3. development: engine/.venv/bin/onyourbox-review in the repository (set at build time)
//
// The built-in AI runtime, llama.cpp's llama-server, is bundled at <Resources>/llama/llama-server
// (app/scripts/fetch-llama.sh) and passed to the engine as ONYOURBOX_REVIEW_LLAMA_SERVER.

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod updates;

use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::Mutex;
use std::time::Duration;

use tauri::{Manager, RunEvent, Url, WebviewWindow};

struct Engine {
    child: Mutex<Option<Child>>,
    // kept open for the engine's lifetime: when it closes, the engine exits
    _stdin: Mutex<Option<ChildStdin>>,
}

fn engine_path(app: &tauri::AppHandle) -> Option<PathBuf> {
    if let Ok(p) = std::env::var("ONYOURBOX_REVIEW_ENGINE").or_else(|_| std::env::var("TANDEM_REVIEW_ENGINE")) {
        let p = PathBuf::from(p);
        if p.exists() {
            return Some(p);
        }
    }
    if let Ok(res) = app.path().resource_dir() {
        let exe = if cfg!(windows) { "onyourbox-review.exe" } else { "onyourbox-review" };
        let p = res.join("engine").join(exe);
        if p.exists() {
            return Some(p);
        }
    }
    // development builds only: release binaries must not carry a path from the build machine
    #[cfg(debug_assertions)]
    {
        let dev = PathBuf::from(env!("ONYOURBOX_REVIEW_DEV_ENGINE"));
        if dev.exists() {
            return Some(dev);
        }
    }
    None
}

fn show_error(win: &WebviewWindow, msg: &str) {
    let js = format!("window.showError && window.showError({})", json_string(msg));
    let _ = win.eval(&js);
}

fn json_string(s: &str) -> String {
    let mut out = String::from("\"");
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => {}
            c if (c as u32) < 0x20 => out.push(' '),
            '<' => out.push_str("\\u003c"),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

fn start_engine(app: &tauri::AppHandle) {
    let win = app.get_webview_window("main").expect("main window");
    let Some(exe) = engine_path(app) else {
        show_error(&win, "The review engine was not found. Set ONYOURBOX_REVIEW_ENGINE to the path of the `onyourbox-review` executable.");
        return;
    };
    let mut cmd = Command::new(&exe);
    if let Ok(res) = app.path().resource_dir() {
        let exe = if cfg!(windows) { "llama-server.exe" } else { "llama-server" };
        let llama = res.join("llama").join(exe);
        if llama.exists() {
            cmd.env("ONYOURBOX_REVIEW_LLAMA_SERVER", llama);
        }
    }
    let spawned = cmd
        .args(["serve", "--port", "0"])
        .env("ONYOURBOX_REVIEW_PARENT_STDIN", "1")
        .env("TANDEM_REVIEW_PARENT_STDIN", "1")
        .env("PYTHONUNBUFFERED", "1")
        .env("ONYOURBOX_DESKTOP_VERSION", env!("CARGO_PKG_VERSION"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn();
    let mut child = match spawned {
        Ok(c) => c,
        Err(e) => {
            show_error(&win, &format!("Could not start the review engine ({}): {}", exe.display(), e));
            return;
        }
    };
    let stdout = child.stdout.take().expect("stdout");
    let stderr = child.stderr.take().expect("stderr");
    let state = app.state::<Engine>();
    *state._stdin.lock().unwrap() = child.stdin.take();
    *state.child.lock().unwrap() = Some(child);

    // keep the last lines of the engine's error output for the error page
    let errlog = std::sync::Arc::new(Mutex::new(Vec::<String>::new()));
    {
        let errlog = errlog.clone();
        std::thread::spawn(move || {
            for line in BufReader::new(stderr).lines().map_while(Result::ok) {
                eprintln!("[engine] {line}");
                let mut v = errlog.lock().unwrap();
                v.push(line);
                if v.len() > 30 {
                    v.remove(0);
                }
            }
        });
    }

    let ready = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    {
        let win = win.clone();
        let ready = ready.clone();
        let errlog = errlog.clone();
        std::thread::spawn(move || {
            for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                if line == "ONYOURBOX_CHECK_UPDATE" || line == "ONYOURBOX_INSTALL_UPDATE" {
                    updates::request(win.clone(), line == "ONYOURBOX_INSTALL_UPDATE");
                } else if let Some(url) = line.strip_prefix("ONYOURBOX_REVIEW_READY ").or_else(|| line.strip_prefix("TANDEM_REVIEW_READY ")) {
                    match Url::parse(url.trim()) {
                        Ok(u) => {
                            ready.store(true, std::sync::atomic::Ordering::SeqCst);
                            let _ = win.navigate(u);
                        }
                        Err(e) => show_error(&win, &format!("The engine sent an invalid address: {e}")),
                    }
                }
            }
            // stdout closed: the engine exited
            if !ready.load(std::sync::atomic::Ordering::SeqCst) {
                std::thread::sleep(Duration::from_millis(300));
                let tail = errlog.lock().unwrap().join("\n");
                show_error(&win, &format!("The review engine stopped while starting.\n\n{tail}"));
            }
        });
    }

    // first start of a Python engine can take a while (imports); warn after 60 s
    {
        let win = win.clone();
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_secs(60));
            if !ready.load(std::sync::atomic::Ordering::SeqCst) {
                show_error(&win, "The review engine did not start within 60 seconds.");
            }
        });
    }
}

fn stop_engine(app: &tauri::AppHandle) {
    if let Some(state) = app.try_state::<Engine>() {
        state._stdin.lock().unwrap().take();
        if let Some(mut child) = state.child.lock().unwrap().take() {
            // give it time to exit on stdin EOF (it stops the built-in AI first), then make sure
            for _ in 0..50 {
                if let Ok(Some(_)) = child.try_wait() {
                    return;
                }
                std::thread::sleep(Duration::from_millis(100));
            }
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .manage(Engine { child: Mutex::new(None), _stdin: Mutex::new(None) })
        .setup(|app| {
            start_engine(app.handle());
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building the app")
        .run(|app, event| {
            if let RunEvent::Exit = event {
                stop_engine(app);
            }
        });
}
