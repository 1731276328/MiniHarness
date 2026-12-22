//! Python FastAPI + Uvicorn sidecar lifecycle manager.
//!
//! Allocates an ephemeral loopback port and one-time Bearer token, starts
//! `python -m uvicorn server.app:app`, probes `/api/health`, and guarantees clean
//! child termination on application exit so no zombie processes remain.

use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::thread;
use std::time::{Duration, Instant};

use rand::RngCore;
use serde::Serialize;

#[derive(Debug, Clone, Serialize)]
pub struct BackendConnectionInfo {
    pub base_url: String,
    pub token: String,
    pub port: u16,
    pub ready: bool,
    pub error: Option<String>,
}

struct SidecarInner {
    child: Option<Child>,
    info: BackendConnectionInfo,
}

pub struct SidecarState {
    inner: Mutex<SidecarInner>,
}

impl SidecarState {
    pub fn new() -> Self {
        Self {
            inner: Mutex::new(SidecarInner {
                child: None,
                info: BackendConnectionInfo {
                    base_url: String::new(),
                    token: String::new(),
                    port: 0,
                    ready: false,
                    error: Some("Sidecar not started yet.".into()),
                },
            }),
        }
    }

    pub fn connection_info(&self) -> BackendConnectionInfo {
        let mut guard = self.inner.lock().expect("sidecar mutex poisoned");
        if let Some(child) = guard.child.as_mut() {
            if let Ok(Some(status)) = child.try_wait() {
                guard.info.ready = false;
                guard.info.error = Some(format!("Python sidecar exited unexpectedly ({status})."));
            }
        }
        guard.info.clone()
    }

    pub fn start(&self) -> Result<BackendConnectionInfo, String> {
        self.stop();

        let port = allocate_free_port()?;
        let token = generate_auth_token();
        let repo_root = resolve_repo_root()?;
        let python_bin = resolve_python_bin(&repo_root);
        let base_url = format!("http://127.0.0.1:{port}");

        let mut cmd = Command::new(&python_bin);
        cmd.current_dir(&repo_root)
            .args([
                "-m",
                "uvicorn",
                "server.app:app",
                "--host",
                "127.0.0.1",
                "--port",
                &port.to_string(),
                "--log-level",
                "warning",
            ])
            .env("MINIHARNESS_DESKTOP_TOKEN", &token)
            .env("PYTHONPATH", build_pythonpath(&repo_root))
            .env("PYTHONUNBUFFERED", "1")
            .stdin(Stdio::null())
            .stdout(Stdio::inherit())
            .stderr(Stdio::inherit());

        let mut child = cmd
            .spawn()
            .map_err(|e| format!("Failed to spawn Python sidecar ({python_bin}): {e}"))?;

        let ready = wait_for_health(port, &mut child, Duration::from_secs(15));
        let info = match ready {
            Ok(()) => BackendConnectionInfo {
                base_url,
                token,
                port,
                ready: true,
                error: None,
            },
            Err(err_msg) => {
                terminate_child(&mut child);
                let info = BackendConnectionInfo {
                    base_url,
                    token: String::new(),
                    port,
                    ready: false,
                    error: Some(err_msg.clone()),
                };
                let mut guard = self.inner.lock().expect("sidecar mutex poisoned");
                guard.child = None;
                guard.info = info;
                return Err(err_msg);
            }
        };

        let mut guard = self.inner.lock().expect("sidecar mutex poisoned");
        guard.child = Some(child);
        guard.info = info.clone();
        Ok(info)
    }

    pub fn stop(&self) {
        let mut guard = self.inner.lock().expect("sidecar mutex poisoned");
        if let Some(mut child) = guard.child.take() {
            terminate_child(&mut child);
        }
        guard.info.ready = false;
    }
}

impl Drop for SidecarState {
    fn drop(&mut self) {
        self.stop();
    }
}

fn allocate_free_port() -> Result<u16, String> {
    let listener = TcpListener::bind("127.0.0.1:0")
        .map_err(|e| format!("Unable to allocate local TCP port: {e}"))?;
    let port = listener
        .local_addr()
        .map_err(|e| format!("Unable to read allocated TCP port: {e}"))?
        .port();
    drop(listener);
    Ok(port)
}

fn generate_auth_token() -> String {
    let mut bytes = [0u8; 32];
    rand::thread_rng().fill_bytes(&mut bytes);
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn resolve_repo_root() -> Result<PathBuf, String> {
    if let Ok(explicit) = std::env::var("MINIHARNESS_REPO_ROOT") {
        let p = PathBuf::from(explicit);
        if p.join("server/app.py").is_file() {
            return Ok(p);
        }
    }

    // Walk up from current working directory and executable directory
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Ok(cwd) = std::env::current_dir() {
        candidates.push(cwd);
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            candidates.push(parent.to_path_buf());
        }
    }

    for start in candidates {
        let mut cur: Option<&Path> = Some(start.as_path());
        while let Some(dir) = cur {
            if dir.join("server/app.py").is_file() && dir.join("src/harness/agent.py").is_file() {
                return Ok(dir.to_path_buf());
            }
            cur = dir.parent();
        }
    }

    Err("Could not locate MiniHarness repository root containing server/app.py.".into())
}

fn resolve_python_bin(repo_root: &Path) -> String {
    if let Ok(explicit) = std::env::var("MINIHARNESS_PYTHON") {
        if !explicit.trim().is_empty() {
            return explicit;
        }
    }

    let local_candidates = [
        repo_root.join(".venv/bin/python"),
        repo_root.join("venv/bin/python"),
        PathBuf::from("/opt/miniconda3/envs/MiniHarness/bin/python"),
        PathBuf::from("/opt/homebrew/Caskroom/miniconda/base/envs/MiniHarness/bin/python"),
    ];
    for candidate in local_candidates {
        if candidate.is_file() {
            return candidate.to_string_lossy().into_owned();
        }
    }

    "python3".into()
}

fn build_pythonpath(repo_root: &Path) -> String {
    let src_dir = repo_root.join("src");
    let base = format!("{}:{}", src_dir.display(), repo_root.display());
    match std::env::var("PYTHONPATH") {
        Ok(existing) if !existing.is_empty() => format!("{base}:{existing}"),
        _ => base,
    }
}

fn wait_for_health(port: u16, child: &mut Child, timeout: Duration) -> Result<(), String> {
    let deadline = Instant::now() + timeout;
    while Instant::now() < deadline {
        if let Ok(Some(status)) = child.try_wait() {
            return Err(format!(
                "Python sidecar terminated prematurely before becoming ready ({status})."
            ));
        }

        if probe_health(port) {
            return Ok(());
        }
        thread::sleep(Duration::from_millis(120));
    }
    Err(format!(
        "Timed out waiting for MiniHarness Python server on 127.0.0.1:{port}."
    ))
}

fn probe_health(port: u16) -> bool {
    let addr = format!("127.0.0.1:{port}");
    let Ok(mut stream) = TcpStream::connect(&addr) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(500)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));
    let req = format!("GET /api/health HTTP/1.1\r\nHost: {addr}\r\nConnection: close\r\n\r\n");
    if stream.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut buf = [0u8; 256];
    match stream.read(&mut buf) {
        Ok(n) if n > 0 => {
            let head = String::from_utf8_lossy(&buf[..n]);
            head.starts_with("HTTP/1.1 200") || head.starts_with("HTTP/1.0 200")
        }
        _ => false,
    }
}

fn terminate_child(child: &mut Child) {
    #[cfg(unix)]
    {
        let pid = child.id().to_string();
        let _ = Command::new("kill").args(["-TERM", &pid]).status();
        let deadline = Instant::now() + Duration::from_secs(2);
        while Instant::now() < deadline {
            if let Ok(Some(_)) = child.try_wait() {
                return;
            }
            thread::sleep(Duration::from_millis(50));
        }
    }
    let _ = child.kill();
    let _ = child.wait();
}
