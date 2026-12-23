//! MiniHarness Desktop Tauri 2 application bridge.
//!
//! Manages the local Python FastAPI sidecar lifecycle and exposes native macOS
//! desktop commands (`pick_workspace_dir`, `reveal_in_finder`, `get_backend_connection`).

pub mod commands;
pub mod sidecar;

use sidecar::SidecarState;
use tauri::{Manager, RunEvent};

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .manage(SidecarState::new())
        .setup(|app| {
            let state = app.state::<SidecarState>();
            if let Err(err) = state.start() {
                eprintln!("[miniharness] Failed to start Python sidecar: {err}");
            }
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.set_focus();
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            commands::get_backend_connection,
            commands::restart_backend,
            commands::pick_workspace_dir,
            commands::reveal_in_finder,
        ])
        .build(tauri::generate_context!())
        .expect("error while building MiniHarness Desktop application");

    app.run(|app_handle, event| {
        if let RunEvent::Exit | RunEvent::ExitRequested { .. } = event {
            if let Some(state) = app_handle.try_state::<SidecarState>() {
                state.stop();
            }
        }
    });
}
