//! Open local files and directories in the desktop default application after an explicit click.

use crate::app_server_session::ThreadParamsMode;
use codex_utils_path_uri::PathUri;
use color_eyre::eyre::Result;
use color_eyre::eyre::WrapErr;
use color_eyre::eyre::ensure;
use std::path::Path;
use std::path::PathBuf;
use std::process::Command;
use std::process::Stdio;

pub(super) fn is_local_file(mode: ThreadParamsMode, path: &PathUri) -> bool {
    mode == ThreadParamsMode::Embedded && !path.to_url().has_host()
}

async fn checked_path(uri: &PathUri) -> Result<PathBuf> {
    let path = uri.to_abs_path()?;
    let target = tokio::fs::canonicalize(path.as_path()).await?;
    let metadata = tokio::fs::metadata(&target).await?;
    ensure!(
        metadata.is_file() || metadata.is_dir(),
        "not a regular file or directory"
    );
    Ok(target)
}

fn viewer_command(path: &Path) -> Command {
    #[cfg(target_os = "linux")]
    let mut command = {
        let mut command = Command::new("gio");
        command.arg("open");
        command
    };
    #[cfg(target_os = "macos")]
    let mut command = Command::new("/usr/bin/open");
    // A canonical absolute path is one native argv element, not a URL or shell fragment.
    command.arg(path);
    command
}

pub(super) async fn open(uri: &PathUri) -> Result<()> {
    let path = checked_path(uri).await?;
    let output = tokio::process::Command::from(viewer_command(&path))
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .output()
        .await
        .wrap_err("could not start the desktop file opener")?;
    ensure!(
        output.status.success(),
        "desktop file opener exited with {}: {}",
        output.status,
        String::from_utf8_lossy(&output.stderr).trim()
    );
    Ok(())
}

#[cfg(test)]
#[path = "native_file_tests.rs"]
mod tests;
