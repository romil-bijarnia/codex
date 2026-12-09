use super::*;
use pretty_assertions::assert_eq;

#[tokio::test]
async fn native_file_preserves_filename_as_one_native_argument() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let file = tmp.path().join("a # % ; $(no) & — résumé.lua");
    tokio::fs::write(&file, b"-- config\n").await?;
    let uri = PathUri::from_host_native_path(&file)?;
    assert!(is_local_file(ThreadParamsMode::Embedded, &uri));
    let checked = checked_path(&uri).await?;
    assert_eq!(checked, file.canonicalize()?);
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
fn native_file_routes_local_types_but_never_remote_host_paths() -> Result<()> {
    for url in [
        "file:///tmp/a.lua",
        "file:///tmp/a.txt",
        "file:///tmp/a.png",
        "file:///tmp/a.pdf",
        "file:///tmp/directory",
    ] {
        let path = PathUri::parse(url)?;
        assert!(is_local_file(ThreadParamsMode::Embedded, &path));
        for mode in [ThreadParamsMode::Remote, ThreadParamsMode::Cloud] {
            assert!(!is_local_file(mode, &path));
        }
    }
    assert!(!is_local_file(
        ThreadParamsMode::Embedded,
        &PathUri::parse("file://server/share/document.pdf")?
    ));
    Ok(())
}

#[tokio::test]
async fn native_file_checks_missing_paths_directories_and_symlinks() -> Result<()> {
    let tmp = tempfile::tempdir()?;
    let path = tmp.path().join("missing.lua");
    assert!(
        checked_path(&PathUri::from_host_native_path(&path)?)
            .await
            .is_err()
    );
    let folder = tmp.path().join("folder with spaces");
    tokio::fs::create_dir(&folder).await?;
    assert_eq!(
        checked_path(&PathUri::from_host_native_path(&folder)?).await?,
        folder.canonicalize()?
    );
    let file = tmp.path().join("config.lua");
    tokio::fs::write(&file, b"-- config").await?;
    std::os::unix::fs::symlink(&file, &path)?;
    assert_eq!(
        checked_path(&PathUri::from_host_native_path(&path)?).await?,
        file.canonicalize()?
    );
    Ok(())
}
