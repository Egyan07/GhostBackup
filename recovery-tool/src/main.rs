//! GhostBackup offline recovery tool.
//!
//! Runs from Windows PE or a Linux recovery environment. It reads the
//! GhostBackup image store from an attached drive, decrypts chunks with the
//! typed encryption key, verifies every chunk hash, and writes the image to a
//! physical disk.

mod chunk;
mod platform;
mod recipe;
mod restore;

use std::fs::{self, File, OpenOptions};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use chunk::KeyMaterial;
use platform::DiskInfo;
use recipe::{list_recipe_files, Recipe};

const VERSION: &str = env!("CARGO_PKG_VERSION");

#[derive(Default)]
struct Options {
    store: Option<PathBuf>,
    image: Option<String>,
    key: Option<String>,
    target_disk: Option<String>,
    target_file: Option<PathBuf>,
    confirm: Option<String>,
    list: bool,
    list_disks: bool,
    help: bool,
    version: bool,
}

fn print_help() {
    println!("GhostBackup Recovery {VERSION}");
    println!();
    println!("Restores a GhostBackup full disk image to a physical disk without Windows.");
    println!("Run without arguments for the guided recovery prompt.");
    println!();
    println!("Options:");
    println!("  --store <folder>        Folder that contains the .ghostbackup store");
    println!("  --image <id>            Image number, for example 1");
    println!("  --list                  List images in the store and exit");
    println!("  --list-disks            List physical disks and exit");
    println!("  --target-disk <number>  Target disk number (Windows PE)");
    println!("  --confirm <number>      Type the same disk number to confirm");
    println!("  --key <key>             Encryption key (omit it to type the key)");
    println!("  --version, --help       Show version or this help");
    println!();
    println!("The guided prompt asks for the backup store, image, target disk, and key.");
    println!("The restore erases the whole target disk.");
}

fn prompt_line(prompt: &str) -> Result<String, String> {
    print!("{prompt}");
    io::stdout().flush().ok();
    let mut line = String::new();
    let read = io::stdin()
        .read_line(&mut line)
        .map_err(|e| format!("Could not read input: {e}"))?;
    if read == 0 {
        return Err("Input ended before the prompt was answered.".into());
    }
    Ok(line.trim().to_string())
}

#[cfg(windows)]
fn read_hidden_line(prompt: &str) -> Result<String, String> {
    use std::ffi::c_void;
    use std::os::windows::io::AsRawHandle;

    extern "system" {
        fn GetConsoleMode(handle: *mut c_void, mode: *mut u32) -> i32;
        fn SetConsoleMode(handle: *mut c_void, mode: u32) -> i32;
    }

    const ENABLE_ECHO_INPUT: u32 = 0x0004;

    print!("{prompt}");
    io::stdout().flush().ok();
    // Toggle echo on the console input buffer while the key is typed.
    let console = OpenOptions::new().read(true).open("CONIN$").ok();
    let mut mode = 0u32;
    let raw = console
        .as_ref()
        .map(|file| file.as_raw_handle() as *mut c_void);
    let masked = match raw {
        Some(handle) => unsafe { GetConsoleMode(handle, &mut mode) != 0 },
        None => false,
    };
    if masked {
        if let Some(handle) = raw {
            unsafe {
                SetConsoleMode(handle, mode & !ENABLE_ECHO_INPUT);
            }
        }
    }
    let mut line = String::new();
    let result = io::stdin().read_line(&mut line);
    if masked {
        if let Some(handle) = raw {
            unsafe {
                SetConsoleMode(handle, mode);
            }
        }
    }
    println!();
    result.map_err(|e| format!("Could not read input: {e}"))?;
    Ok(line.trim().to_string())
}

#[cfg(not(windows))]
fn read_hidden_line(prompt: &str) -> Result<String, String> {
    prompt_line(prompt)
}

fn parse_args() -> Result<Options, String> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut opts = Options::default();
    let mut index = 0usize;
    while index < args.len() {
        let arg = args[index].as_str();
        let mut next = |name: &str| -> Result<String, String> {
            index += 1;
            args.get(index)
                .cloned()
                .ok_or_else(|| format!("{name} needs a value"))
        };
        match arg {
            "--store" => opts.store = Some(PathBuf::from(next("--store")?)),
            "--image" => opts.image = Some(next("--image")?),
            "--key" => opts.key = Some(next("--key")?),
            "--target-disk" => opts.target_disk = Some(next("--target-disk")?),
            "--target-file" => opts.target_file = Some(PathBuf::from(next("--target-file")?)),
            "--confirm" => opts.confirm = Some(next("--confirm")?),
            "--list" => opts.list = true,
            "--list-disks" => opts.list_disks = true,
            "--help" | "-h" => opts.help = true,
            "--version" | "-V" => opts.version = true,
            other => return Err(format!("Unknown option: {other}")),
        }
        index += 1;
    }
    Ok(opts)
}

fn resolve_store(custom: Option<&Path>, interactive: bool) -> Result<PathBuf, String> {
    if let Some(path) = custom {
        if !platform::is_store_root(path) {
            return Err(format!(
                "{} is not a GhostBackup store. Pick the folder that contains .ghostbackup.",
                path.display()
            ));
        }
        return Ok(path.to_path_buf());
    }
    let found = platform::find_store_roots();
    if found.is_empty() {
        if !interactive {
            return Err("No GhostBackup store was found. Use --store <folder>.".into());
        }
        println!("No GhostBackup store was found on connected drives.");
        println!("Plug in the backup drive, then enter the folder that contains .ghostbackup.");
        loop {
            let answer = prompt_line("Backup store folder: ")?;
            if answer.is_empty() {
                return Err("Restore cancelled.".into());
            }
            let path = PathBuf::from(answer);
            if platform::is_store_root(&path) {
                return Ok(path);
            }
            println!("That folder does not contain .ghostbackup\\images. Try again.");
        }
    }
    if found.len() == 1 || !interactive {
        return Ok(found[0].clone());
    }
    println!("Backup stores found:");
    for (idx, root) in found.iter().enumerate() {
        let count = list_recipe_files(root).map(|v| v.len()).unwrap_or(0);
        println!("  {}. {} ({count} images)", idx + 1, root.display());
    }
    let choice = prompt_line("Choose a backup store [1]: ")?;
    let selected = if choice.is_empty() {
        1usize
    } else {
        choice
            .parse::<usize>()
            .map_err(|_| "Enter a store number from the list.".to_string())?
    };
    if selected == 0 || selected > found.len() {
        return Err("Store number is not in the list.".into());
    }
    Ok(found[selected - 1].clone())
}

fn load_recipe_selector(store: &Path, selector: &str) -> Result<(String, Recipe), String> {
    let path = Path::new(selector);
    if path.is_file() {
        let recipe = Recipe::load(path)?;
        let id = path
            .file_stem()
            .and_then(|s| s.to_str())
            .map(|s| s.trim_start_matches("image_").to_string())
            .unwrap_or_else(|| selector.to_string());
        return Ok((id, recipe));
    }
    let id = selector
        .trim()
        .trim_start_matches("image_")
        .trim_end_matches(".json");
    if id.is_empty() || !id.chars().all(|c| c.is_ascii_digit()) {
        return Err(format!("Invalid image number: {selector}"));
    }
    let path = recipe::images_dir(store).join(format!("image_{id}.json"));
    if !path.is_file() {
        return Err(format!("Image #{id} was not found in the store."));
    }
    Ok((id.to_string(), Recipe::load(&path)?))
}

fn image_summary(id: &str, recipe: &Recipe) -> String {
    let model = recipe
        .disk_model
        .as_deref()
        .filter(|m| !m.trim().is_empty())
        .unwrap_or("unknown disk");
    let created = recipe
        .created_at
        .as_deref()
        .filter(|c| !c.trim().is_empty())
        .map(|c| c.chars().take(19).collect::<String>().replace('T', " "))
        .unwrap_or_default();
    let encrypted = recipe
        .chunks
        .iter()
        .any(|c| c.key_fingerprint != "plain");
    let mut parts = vec![
        format!("Image #{id}"),
        model.to_string(),
        platform::human_size(recipe.disk_size),
        format!("{} chunks", recipe.chunks.len()),
        if encrypted {
            "encrypted".to_string()
        } else {
            "not encrypted".to_string()
        },
    ];
    if !created.is_empty() {
        parts.push(created);
    }
    parts.join(" | ")
}

fn list_images_in_store(store: &Path) -> Result<Vec<(String, PathBuf, Recipe)>, String> {
    let files = list_recipe_files(store)?;
    let mut out = Vec::new();
    for (id, path) in files {
        match Recipe::load(&path) {
            Ok(recipe) => out.push((id, path, recipe)),
            Err(error) => eprintln!("Skipping image #{id}: {error}"),
        }
    }
    if out.is_empty() {
        return Err("No valid GhostBackup images were found in the store.".into());
    }
    Ok(out)
}

fn choose_image(store: &Path, selector: Option<&str>) -> Result<(String, Recipe), String> {
    if let Some(selector) = selector {
        return load_recipe_selector(store, selector);
    }
    let images = list_images_in_store(store)?;
    println!();
    println!("Images in the backup store:");
    for (idx, (id, _, recipe)) in images.iter().enumerate() {
        println!("  {}. {}", idx + 1, image_summary(id, recipe));
    }
    let choice = prompt_line("Choose an image [1]: ")?;
    let selected = if choice.is_empty() {
        1usize
    } else {
        choice
            .parse::<usize>()
            .map_err(|_| "Enter an image number from the list.".to_string())?
    };
    if selected == 0 || selected > images.len() {
        return Err("Image number is not in the list.".into());
    }
    let (id, _, recipe) = images.into_iter().nth(selected - 1).unwrap();
    Ok((id, recipe))
}

fn prepare_key(
    recipe: &Recipe,
    supplied: Option<&str>,
    interactive: bool,
) -> Result<Option<KeyMaterial>, String> {
    let expected = recipe.encrypted_fingerprint()?;
    let Some(expected_fp) = expected else {
        return Ok(None);
    };
    if let Some(text) = supplied {
        let key = KeyMaterial::derive(text, &recipe.salt_bytes()?)?;
        if key.fingerprint != expected_fp {
            return Err("Wrong encryption key for this image.".into());
        }
        return Ok(Some(key));
    }
    if !interactive {
        return Err("This image is encrypted. Pass --key <key> to restore it.".into());
    }
    let salt = recipe.salt_bytes()?;
    for _ in 0..3 {
        let text = read_hidden_line("Encryption key (input hidden): ")?;
        if text.is_empty() {
            println!("The key is required for this image.");
            continue;
        }
        match KeyMaterial::derive(&text, &salt) {
            Ok(key) if key.fingerprint == expected_fp => return Ok(Some(key)),
            Ok(_) => println!("Wrong encryption key. Try again."),
            Err(error) => println!("{error}"),
        }
    }
    Err("Too many wrong encryption key attempts.".into())
}

struct ProgressPrinter {
    last_time: Instant,
    last_percent: u64,
    started: bool,
}

impl ProgressPrinter {
    fn new() -> Self {
        Self {
            last_time: Instant::now(),
            last_percent: 101,
            started: false,
        }
    }

    fn update(&mut self, done: u64, total: u64) {
        let percent = if total == 0 {
            100
        } else {
            ((done as u128 * 100) / total as u128).min(100) as u64
        };
        if percent != self.last_percent
            && (self.last_time.elapsed() >= Duration::from_millis(300) || percent == 100)
        {
            print!("\rRestoring... {percent:3}%");
            io::stdout().flush().ok();
            self.last_percent = percent;
            self.last_time = Instant::now();
            self.started = true;
        }
    }

    fn finish(&self) {
        if self.started {
            println!();
        }
    }
}

fn print_disks(disks: &[DiskInfo]) {
    for disk in disks {
        println!("  {}. {}", disk.id, disk.label);
    }
}

fn choose_and_open_target(recipe: &Recipe, opts: &Options, interactive: bool) -> Result<(File, u64), String> {
    if let Some(path) = opts.target_file.as_ref() {
        if path.exists() {
            return Err(format!(
                "Target file {} already exists. Pick a new file path.",
                path.display()
            ));
        }
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .create_new(true)
            .open(path)
            .map_err(|e| format!("Could not create target file {}: {e}", path.display()))?;
        file.set_len(recipe.disk_size)
            .map_err(|e| format!("Could not size target file: {e}"))?;
        return Ok((file, recipe.disk_size));
    }

    let disks = platform::list_disks()?;
    if let Some(target_disk) = opts.target_disk.as_deref() {
        let confirm = opts
            .confirm
            .as_deref()
            .ok_or_else(|| "Pass --confirm <number> to confirm the target disk.".to_string())?;
        if confirm.trim() != target_disk.trim() {
            return Err("Typed disk number does not match the target disk. Restore cancelled.".into());
        }
        return platform::open_disk_target(target_disk, recipe.disk_size);
    }

    println!();
    println!("Physical disks on this PC:");
    print_disks(&disks);
    println!();
    let target_id = prompt_line("Choose the target disk: ")?;
    let target = disks
        .iter()
        .find(|d| d.id.eq_ignore_ascii_case(target_id.trim()))
        .ok_or_else(|| format!("Disk {target_id} is not in the list."))?;
    println!();
    println!("Target disk: {}", target.label);
    println!("The restore will erase all data on this disk.");
    let confirm = prompt_line(&format!(
        "Type {} again to confirm the target disk: ",
        target.id
    ))?;
    if !confirm.eq_ignore_ascii_case(&target.id) {
        return Err("Confirmation did not match. Restore cancelled.".into());
    }
    let final_confirm = prompt_line("Type YES to erase the disk and start restore: ")?;
    if final_confirm != "YES" {
        return Err("Restore cancelled.".into());
    }
    let _ = interactive;
    platform::open_disk_target(&target.id, recipe.disk_size)
}

fn restore_to_new_file(path: &Path, store: &Path, recipe: &Recipe, key: Option<&KeyMaterial>) -> Result<(), String> {
    let mut file = OpenOptions::new()
        .read(true)
        .write(true)
        .create_new(true)
        .open(path)
        .map_err(|e| format!("Could not create target file {}: {e}", path.display()))?;
    file.set_len(recipe.disk_size)
        .map_err(|e| format!("Could not size target file: {e}"))?;
    let mut printer = ProgressPrinter::new();
    let result = restore::restore_recipe(
        store,
        recipe,
        key,
        &mut file,
        recipe.disk_size,
        |done, total| printer.update(done, total),
    );
    printer.finish();
    drop(file);
    if let Err(error) = result {
        let _ = fs::remove_file(path);
        return Err(error);
    }
    Ok(())
}

fn run(opts: Options) -> Result<(), String> {
    if opts.version {
        println!("GhostBackup Recovery {VERSION}");
        return Ok(());
    }
    if opts.help {
        print_help();
        return Ok(());
    }
    if opts.list_disks {
        let disks = platform::list_disks()?;
        print_disks(&disks);
        return Ok(());
    }
    let interactive = opts.target_disk.is_none() && opts.target_file.is_none();
    let store = resolve_store(opts.store.as_deref(), interactive)?;
    if opts.list {
        let images = list_images_in_store(&store)?;
        println!("Backup store: {}", store.display());
        for (id, path, recipe) in images {
            let _ = path;
            println!("  {}", image_summary(&id, &recipe));
        }
        return Ok(());
    }

    let (image_id, recipe) = choose_image(&store, opts.image.as_deref())?;
    println!();
    println!("Selected: {}", image_summary(&image_id, &recipe));
    println!("Target disk size: {}", platform::human_size(recipe.disk_size));

    let key = prepare_key(&recipe, opts.key.as_deref(), interactive)?;
    if recipe.chunks.iter().any(|c| c.key_fingerprint != "plain") && key.is_some() {
        println!("Encryption key accepted.");
    }

    if let Some(path) = opts.target_file.as_ref() {
        println!("Restoring to test file: {}", path.display());
        restore_to_new_file(path, &store, &recipe, key.as_ref())?;
        println!(
            "Restore complete ({} written).",
            platform::human_size(recipe.disk_size)
        );
        return Ok(());
    }

    let (mut target, target_size) = choose_and_open_target(&recipe, &opts, interactive)?;
    println!("Restoring image #{image_id}...");
    println!("Do not turn off the PC or unplug the drives during restore.");
    let mut printer = ProgressPrinter::new();
    let result = restore::restore_recipe(
        &store,
        &recipe,
        key.as_ref(),
        &mut target,
        target_size,
        |done, total| printer.update(done, total),
    );
    printer.finish();
    drop(target);
    result?;
    println!(
        "Restore complete ({} written).",
        platform::human_size(recipe.disk_size)
    );
    println!("Remove the recovery media and backup drive, then restart the PC.");
    Ok(())
}

fn main() {
    let opts = match parse_args() {
        Ok(opts) => opts,
        Err(error) => {
            eprintln!("Error: {error}");
            eprintln!("Run with --help for options.");
            std::process::exit(2);
        }
    };
    if let Err(error) = run(opts) {
        eprintln!();
        eprintln!("Restore failed: {error}");
        std::process::exit(1);
    }
}
