//! Native macOS & desktop Tauri commands exposed to the Vue 3 frontend.

use std::path::Path;
use std::process::Command;

use tauri::{AppHandle, State};
use tauri_plugin_dialog::DialogExt;

use crate::sidecar::{BackendConnectionInfo, SidecarState};

#[tauri::command]
pub fn get_backend_connection(state: State<'_, SidecarState>) -> BackendConnectionInfo {
    state.connection_info()
}

#[tauri::command]
pub fn restart_backend(state: State<'_, SidecarState>) -> Result<BackendConnectionInfo, String> {
    state.start()
}

#[tauri::command]
pub async fn pick_workspace_dir(
    app: AppHandle,
    initial_dir: Option<String>,
) -> Result<Option<String>, String> {
    let (tx, rx) = std::sync::mpsc::channel();
    let mut dialog = app.dialog().file().set_title("Choose Workspace Directory");
    if let Some(dir) = initial_dir {
        let p = Path::new(&dir);
        if p.is_dir() {
            dialog = dialog.set_directory(p);
        }
    }

    dialog.pick_folder(move |folder_path| {
        let resolved = folder_path.map(|fp| fp.to_string());
        let _ = tx.send(resolved);
    });

    rx.recv()
        .map_err(|e| format!("Failed to receive folder picker result: {e}"))
}

#[tauri::command]
pub fn reveal_in_finder(path: String) -> Result<(), String> {
    let target = Path::new(&path);
    if !target.exists() {
        return Err(format!("Path does not exist: {path}"));
    }

    #[cfg(target_os = "macos")]
    {
        let mut cmd = Command::new("open");
        if target.is_file() {
            cmd.arg("-R").arg(target);
        } else {
            cmd.arg(target);
        }
        cmd.status()
            .map_err(|e| format!("Failed to launch Finder: {e}"))?;
        return Ok(());
    }

    #[cfg(target_os = "windows")]
    {
        Command::new("explorer")
            .arg(format!("/select,{}", target.display()))
            .status()
            .map_err(|e| format!("Failed to launch Explorer: {e}"))?;
        return Ok(());
    }

    #[cfg(all(unix, not(target_os = "macos")))]
    {
        let dir = if target.is_dir() {
            target
        } else {
            target.parent().unwrap_or(target)
        };
        Command::new("xdg-open")
            .arg(dir)
            .status()
            .map_err(|e| format!("Failed to launch file manager: {e}"))?;
        return Ok(());
    }
}
