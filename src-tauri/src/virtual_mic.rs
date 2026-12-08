//! The virtual microphone (the echo-cancelled mic other apps pick, backend
//! audio/echo_cancel.py) from the tray's "Virtual mic" item and `mnemosyne --mic on|off|toggle`.
//! The shell has no API token: `/api/audio/virtual-mic` is in the backend's LOCAL_PATHS.
//! A Mac has no virtual source, so the tray item is Linux only (the backend refuses there).

#![cfg_attr(not(target_os = "linux"), allow(dead_code))] // the tray item is Linux only

use log::{info, warn};
use tauri::{menu::MenuItem, AppHandle, Manager, Wry};

const PATH: &str = "/api/audio/virtual-mic";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Want {
    On,
    Off,
    Toggle,
}

/// `--mic on|off|toggle` (or `--mic=on`); a bare `--mic` toggles.
pub fn from_args<I: IntoIterator<Item = S>, S: AsRef<str>>(args: I) -> Option<Want> {
    let mut it = args.into_iter();
    while let Some(a) = it.next() {
        let a = a.as_ref();
        let value = if a == "--mic" {
            it.next().map(|v| v.as_ref().to_string())
        } else if let Some(v) = a.strip_prefix("--mic=") {
            Some(v.to_string())
        } else {
            continue;
        };
        return match value.as_deref() {
            Some("on") => Some(Want::On),
            Some("off") => Some(Want::Off),
            Some("toggle") | None => Some(Want::Toggle),
            Some(other) => {
                warn!("--mic {other}: expected on, off or toggle");
                None
            }
        };
    }
    None
}

/// The tray's item, when there is a tray (Linux).
pub struct TrayItem(pub MenuItem<Wry>);

pub fn label(on: bool) -> &'static str {
    if on {
        "Virtual mic: on"
    } else {
        "Virtual mic: off"
    }
}

fn show_state(app: &AppHandle, on: bool) {
    if let Some(item) = app.try_state::<TrayItem>() {
        let _ = item.0.set_text(label(on));
    }
}

/// (supported, on) from the backend, None when it does not answer.
fn state() -> Option<(bool, bool)> {
    let v = super::backend_request("GET", PATH, "")?;
    Some((v.get("supported")?.as_bool()?, v.get("on")?.as_bool()?))
}

/// The backend's answer, waiting up to `wait_secs` for it to come up.
fn state_within(wait_secs: u64) -> Option<(bool, bool)> {
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(wait_secs);
    loop {
        if let Some(s) = state() {
            return Some(s);
        }
        if std::time::Instant::now() >= deadline {
            return None;
        }
        std::thread::sleep(std::time::Duration::from_millis(1000));
    }
}

/// Turn it on, off or over, on a thread of its own (the requests block); the tray item follows.
pub fn spawn(app: &AppHandle, want: Want, wait_secs: u64) {
    let app = app.clone();
    let _ = std::thread::Builder::new()
        .name("virtual-mic".into())
        .spawn(move || {
            let Some((supported, on)) = state_within(wait_secs) else {
                warn!("Virtual mic: the backend is not answering");
                return;
            };
            if !supported {
                warn!("Virtual mic: not available on this computer");
                return;
            }
            let target = match want {
                Want::On => true,
                Want::Off => false,
                Want::Toggle => !on,
            };
            match super::backend_request("POST", PATH, &format!("{{\"on\":{target}}}")) {
                Some(v) => {
                    let now = v.get("on").and_then(|b| b.as_bool()).unwrap_or(on);
                    info!("Virtual mic turned {}", if now { "on" } else { "off" });
                    show_state(&app, now);
                }
                None => warn!("Virtual mic: the backend refused (its log says why)"),
            }
        });
}

/// Once the backend answers, the tray item shows its state (disabled where there is none).
pub fn refresh_when_up(app: &AppHandle) {
    let app = app.clone();
    let _ = std::thread::Builder::new()
        .name("virtual-mic-state".into())
        .spawn(move || match state_within(300) {
            Some((true, on)) => show_state(&app, on),
            Some((false, _)) => {
                if let Some(item) = app.try_state::<TrayItem>() {
                    let _ = item.0.set_text("Virtual mic: unavailable");
                    let _ = item.0.set_enabled(false);
                }
            }
            None => {}
        });
}

/// The window tells the tray after it changed the virtual mic (Settings > Recording).
#[tauri::command]
pub fn set_virtual_mic_state(app: AppHandle, on: bool) {
    show_state(&app, on);
}

#[cfg(test)]
mod tests {
    use super::{from_args, Want};

    #[test]
    fn parses_mic_args() {
        assert_eq!(from_args(["mnemosyne", "--mic", "on"]), Some(Want::On));
        assert_eq!(from_args(["mnemosyne", "--mic", "off"]), Some(Want::Off));
        assert_eq!(from_args(["mnemosyne", "--mic=toggle"]), Some(Want::Toggle));
        assert_eq!(from_args(["mnemosyne", "--mic"]), Some(Want::Toggle));
        assert_eq!(from_args(["mnemosyne", "--mic", "loud"]), None);
        assert_eq!(from_args(["mnemosyne", "--toggle"]), None);
    }
}
