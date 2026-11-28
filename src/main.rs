use anyhow::{bail, Context, Result};
use std::env;
use std::ffi::{OsStr, OsString};
use std::fs::OpenOptions;
use std::io::Write;
use std::os::unix::fs::MetadataExt;
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use strata_worktrees::{install, registry, seed};

const HELP: &str = "Anton Worktrees
anton-worktrees [COMMAND]

  install | uninstall         Manage the per-user maintenance service
  watch DIR | unwatch DIR     Manage automatic discovery under a directory
  register DIR | unregister DIR
                              Manage a single repository
  enable-shell | disable-shell
                              Manage the optional Git command on PATH
  maintain | warm             Run one background pass or prepare seeds
  clear-seeds | status        Clear cached seeds or report current settings";

struct Add<'a> {
    cwd: PathBuf,
    target: &'a OsStr,
    reference: &'a str,
    options: seed::AddOptions<'a>,
}

fn parse_add(args: &[OsString]) -> Option<Add<'_>> {
    let mut rest = args;
    let mut parents = Vec::new();
    let mut workers = false;
    while let [option, value, tail @ ..] = rest {
        match option.to_str() {
            Some("-C") => parents.push(value),
            Some("-c") if value == "checkout.workers=0" => workers = true,
            _ => break,
        }
        rest = tail;
    }
    let [command, action, tail @ ..] = rest else {
        return None;
    };
    if command != "worktree" || action != "add" {
        return None;
    }
    rest = tail;
    let locked = rest.first().is_some_and(|arg| arg == "--lock");
    let mut reason = None;
    if locked {
        rest = &rest[1..];
        if let [option, value, tail @ ..] = rest {
            if option == "--reason" {
                reason = Some(value.to_str()?);
                rest = tail;
            }
        }
    }
    let detach = rest.first().is_some_and(|arg| arg == "--detach");
    if detach {
        rest = &rest[1..];
    }
    if rest.first().is_some_and(|arg| arg == "--") {
        rest = &rest[1..];
    }
    let [target, reference] = rest else {
        return None;
    };
    let reference = reference.to_str()?;
    if target.is_empty()
        || target.as_encoded_bytes().starts_with(b"-")
        || reference.is_empty()
        || reference.starts_with('-')
    {
        return None;
    }
    let mut cwd = env::current_dir().ok()?;
    for parent in parents.into_iter().filter(|p| !p.is_empty()) {
        cwd.push(parent);
        if !cwd.is_dir() {
            return None;
        }
        // Git applies each -C with chdir, resolving symlinks before the next -C.
        cwd = cwd.canonicalize().ok()?;
    }
    Some(Add {
        cwd,
        target,
        reference,
        options: seed::AddOptions {
            detach,
            locked,
            reason,
            checkout_workers: workers,
        },
    })
}

fn native_locale() -> bool {
    let locale = ["LC_ALL", "LC_MESSAGES", "LANG"]
        .iter()
        .find_map(|key| env::var_os(key).filter(|v| !v.is_empty()))
        .unwrap_or_else(|| "C".into());
    let Some(locale) = locale.to_str() else {
        return false;
    };
    if matches!(locale, "C" | "POSIX") {
        return true;
    }
    let language = env::var_os("LANGUAGE").unwrap_or_default();
    language.to_str().is_some_and(|languages| {
        std::iter::once(locale)
            .chain(languages.split(':'))
            .all(|name| {
                matches!(
                    name.split(['@', '.', '_'])
                        .next()
                        .unwrap_or("")
                        .to_ascii_lowercase()
                        .as_str(),
                    "" | "c" | "posix" | "en"
                )
            })
    })
}

fn accelerated(git: &Path, add: Add<'_>) -> Result<Option<i32>> {
    if !native_locale() || !seed::supported_environment() {
        return Ok(None);
    }
    // All enrollment failures precede publication and can safely defer to Git.
    let Ok(state) = registry::state() else {
        return Ok(None);
    };
    if !state.join("repositories.json").is_file() && !state.join("trusted-roots.json").is_file() {
        return Ok(None);
    }
    // A registered ordinary checkout already gives us an unambiguous directory
    // to try. Prepared::prepare resolves the actual common directory with Git
    // and checks the seed identity before it can use any cached content.
    let local = add.cwd.join(".git");
    let use_local = local
        .symlink_metadata()
        .is_ok_and(|entry| entry.is_dir() && entry.uid() == unsafe { libc::getuid() })
        && matches!(local.join("commondir").symlink_metadata(), Err(e) if e.kind() == std::io::ErrorKind::NotFound)
        && registry::registered(&state, &local).unwrap_or(false);
    let (common, known) = if use_local {
        (local, true)
    } else {
        let Ok(common) = registry::common(git, &add.cwd) else {
            return Ok(None);
        };
        let known = registry::registered(&state, &common).unwrap_or(false);
        (common, known)
    };
    if !known
        && !(registry::can_enroll(&state, &add.cwd).unwrap_or(false)
            && registry::can_enroll(&state, &common).unwrap_or(false)
            && registry::register(git, &state, &add.cwd, false, true).unwrap_or(false))
    {
        return Ok(None);
    }

    let result = seed::try_add_enrolled(
        git,
        &add.cwd,
        &add.cwd.join(add.target),
        add.reference,
        &registry::cache(&state, &common),
        add.options,
        Some(&common),
    )?;
    if result.is_some() {
        if let Some(path) = env::var_os("STRATA_TRACE") {
            if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(path) {
                let _ = file.write_all(b"seed-hit\n");
            }
        }
    } else {
        let _ = registry::request(&state, &common, git, add.reference);
    }
    Ok(result)
}

fn dispatch(git: &Path, args: &[OsString]) -> Result<i32> {
    if env::var_os("STRATA_BYPASS").is_none() {
        if let Some(add) = parse_add(args) {
            if let Some(code) = accelerated(git, add)? {
                return Ok(code);
            }
        }
    }
    Err(Command::new(git).args(args).exec()).with_context(|| format!("executing {}", git.display()))
}

fn run() -> Result<i32> {
    let mut args = env::args_os();
    let shim = args
        .next()
        .is_some_and(|arg| Path::new(&arg).file_name() == Some(OsStr::new("git")));
    let args: Vec<_> = args.collect();
    if shim {
        let git = match registry::git() {
            Ok(git) => git,
            Err(e) => {
                eprintln!("git: {e}");
                return Ok(127);
            }
        };
        return dispatch(&git, &args);
    }
    let Some(command) = args.first().and_then(|arg| arg.to_str()) else {
        println!("{HELP}");
        return Ok(if args.is_empty() { 0 } else { 2 });
    };
    match (command, &args[1..]) {
        ("--help" | "-h" | "help", []) => println!("{HELP}"),
        ("--version" | "-V", []) => println!("strata-worktrees {}", env!("CARGO_PKG_VERSION")),
        ("install" | "uninstall" | "enable-shell" | "disable-shell", []) => {
            install::manage(command, &registry::state()?)?;
        }
        ("dispatch", [git, rest @ ..]) if Path::new(git).is_absolute() => {
            return dispatch(Path::new(git), rest);
        }
        #[cfg(target_os = "linux")]
        ("maintain", [option]) if option == "--backlog" => {
            registry::manage(command, &args[1..], &registry::git()?, &registry::state()?)?;
        }
        ("register" | "unregister" | "watch" | "unwatch", [_])
        | ("clear-seeds" | "warm" | "maintain" | "status", []) => {
            registry::manage(command, &args[1..], &registry::git()?, &registry::state()?)?;
        }
        _ => bail!("invalid command or arguments\n{HELP}"),
    }
    Ok(0)
}

fn main() {
    match run() {
        Ok(code) => std::process::exit(code),
        Err(error) => {
            eprintln!("strata-worktrees: {error:#}");
            std::process::exit(1);
        }
    }
}
