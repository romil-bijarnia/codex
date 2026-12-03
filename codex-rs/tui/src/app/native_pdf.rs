//! Desktop handoff for an explicitly opened local PDF; never dispatch arbitrary file types.

use crate::app_server_session::ThreadParamsMode;
use codex_utils_path_uri::PathUri;
use color_eyre::eyre::Result;
use color_eyre::eyre::WrapErr;
use color_eyre::eyre::ensure;
use std::path::Path;
use std::path::PathBuf;
use std::process::Command;
use std::process::Stdio;
use tokio::io::AsyncReadExt;

pub(super) fn is_local_pdf(mode: ThreadParamsMode, path: &PathUri) -> bool {
    mode == ThreadParamsMode::Embedded
        && !path.to_url().has_host()
        && path
            .basename()
            .is_some_and(|name| has_pdf_extension(Path::new(&name)))
}

fn has_pdf_extension(path: &Path) -> bool {
    path.extension()
        .is_some_and(|ext| ext.eq_ignore_ascii_case("pdf"))
}

async fn checked_pdf(uri: &PathUri) -> Result<PathBuf> {
    let path = uri.to_abs_path()?;
    let target = tokio::fs::canonicalize(path.as_path()).await?;
    ensure!(
        has_pdf_extension(&target) && tokio::fs::metadata(&target).await?.is_file(),
        "not a regular PDF file"
    );
    let mut header = [0; 5];
    tokio::fs::File::open(&target)
        .await?
        .read_exact(&mut header)
        .await
        .wrap_err("missing PDF header")?;
    ensure!(&header == b"%PDF-", "missing PDF header");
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
    let path = checked_pdf(uri).await?;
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
#[path = "native_pdf_tests.rs"]
mod tests;
