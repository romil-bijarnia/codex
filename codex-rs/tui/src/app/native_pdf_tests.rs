use super::*;
use pretty_assertions::assert_eq;

#[tokio::test]
async fn local_pdf_preserves_filename_as_one_native_argument() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let pdf = tmp.path().join("a # % ; $(no) & — résumé.PdF");
    tokio::fs::write(&pdf, b"%PDF-1.7\n").await?;
    let uri = PathUri::from_host_native_path(&pdf)?;
    assert!(is_local_pdf(ThreadParamsMode::Embedded, &uri));
    let checked = checked_pdf(&uri).await?;
    assert_eq!(checked, pdf.canonicalize()?);
    let command = viewer_command(&checked);
    let args = command.get_args().collect::<Vec<_>>();
    #[cfg(target_os = "linux")]
    {
        assert_eq!(command.get_program(), "gio");
        assert_eq!(
            args,
            vec![std::ffi::OsStr::new("open"), checked.as_os_str()]
        );
    }
    #[cfg(target_os = "macos")]
    {
        assert_eq!(command.get_program(), "/usr/bin/open");
        assert_eq!(args, vec![checked.as_os_str()]);
    }
    Ok(())
}

#[test]
fn native_pdf_is_not_a_remote_or_general_file_opener() -> Result<()> {
    let pdf = PathUri::parse("file:///tmp/document.PDF")?;
    for mode in [ThreadParamsMode::Remote, ThreadParamsMode::Cloud] {
        assert!(!is_local_pdf(mode, &pdf));
    }
    for url in [
        "file://server/share/document.pdf",
        "file:///tmp/a.txt",
        "file:///tmp/a.png",
    ] {
        assert!(!is_local_pdf(
            ThreadParamsMode::Embedded,
            &PathUri::parse(url)?
        ));
    }
    Ok(())
}

#[tokio::test]
async fn native_pdf_rejects_missing_directory_spoofed_or_retargeted_files() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let pdf = tmp.path().join("a.pdf");
    let uri = PathUri::from_host_native_path(&pdf)?;
    assert!(checked_pdf(&uri).await.is_err());
    std::fs::create_dir(&pdf)?;
    assert!(checked_pdf(&uri).await.is_err());
    std::fs::remove_dir(&pdf)?;
    std::fs::write(&pdf, b"[Desktop Entry]\n")?;
    assert!(checked_pdf(&uri).await.is_err());
    std::fs::remove_file(&pdf)?;
    let other = tmp.path().join("not-a-pdf.desktop");
    std::fs::write(&other, b"%PDF-1.7")?;
    std::os::unix::fs::symlink(other, pdf)?;
    assert!(checked_pdf(&uri).await.is_err());
    Ok(())
}
