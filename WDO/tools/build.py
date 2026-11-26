r"""Builds the WDO-Setup.exe installer (with the app inside) and proves that it works. Normally run through build_setup.bat.

    python tools/build.py              builds release/WDO-Setup.exe, the one file to share
    python tools/build.py --portable   ... and also release/WDO-portable.exe (the app alone, no installer)
    python tools/build.py --folder     build the app as a folder inside the installer (the installer is still one file)
    python tools/build.py --no-setup   only the app, as release/WDO-portable.exe
    python tools/build.py --repo yourname/WDO         build the update address into the app (see README: Updates)
    python tools/build.py --expect-tag v1.3.0         stop at once unless the tag matches APP_VERSION in src/core.py

Every build is started once in test mode. The installer is also run for real: it installs the app into a temporary
folder, the installed copy is started, and the uninstaller removes it again. If a build will not start, a simpler one
is tried automatically. All temporary files live in _build (safe to delete); only the result goes to release.
yt-dlp, Deno and ffmpeg are NOT packed into either exe: Setup and WDO download and update them themselves.
"""
import importlib
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True                  # no __pycache__ folders next to the source

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SRC = ROOT / 'src'
BUILD = ROOT / '_build'                         # everything temporary: PyInstaller's work files, spec files, the log
RELEASE = ROOT / 'release'                      # the result only
NAME = 'WDO'
SETUP_NAME = 'WDO-Setup'
LOG = BUILD / 'build.log'
DIST = BUILD / 'dist'
REPO_FILE = 'update_repo.txt'                   # the update address, built into the app (read by src/updater.py)
REPO_PATTERN = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+')

NEEDED_FILES = ['src/app.py', 'src/core.py', 'src/theme.py', 'src/installer.py', 'src/updater.py', 'src/assets/wdo.ico',
                'tools/splash.png', 'tools/splash_setup.png']
CHECKS = [
    ('tkinter', 'This Python has no Tcl/Tk. Run the Python installer again, choose Modify and tick "tcl/tk and IDLE".'),
    ('customtkinter', 'Run build_setup.bat again so it can install it.'),
    ('PIL', 'Run build_setup.bat again so it can install it.'),
    ('mutagen', 'Run build_setup.bat again so it can install it.'),
    ('PyInstaller', 'Run build_setup.bat again so it can install it.'),
]

# Shown in the file's Properties > Details tab in Windows Explorer.
VERSION_TEMPLATE = """# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'codenamechannox'),
      StringStruct('FileDescription', '{description}'),
      StringStruct('FileVersion', '{dotted}'),
      StringStruct('InternalName', '{product}'),
      StringStruct('LegalCopyright', 'Made by codenamechannox'),
      StringStruct('OriginalFilename', '{original}'),
      StringStruct('ProductName', '{product}'),
      StringStruct('ProductVersion', '{dotted}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""

LOUD = ('ERROR', 'WARNING', 'Building EXE', 'Building PKG', 'Building COLLECT', 'completed successfully', 'plash')


def say(text: str = '', echo: bool = True) -> None:
    BUILD.mkdir(parents=True, exist_ok=True)
    if echo:
        try:
            print(text, flush=True)
        except UnicodeEncodeError:
            print(text.encode('ascii', 'replace').decode(), flush=True)
    try:
        with open(LOG, 'a', encoding='utf-8') as handle:
            handle.write(text + '\n')
    except OSError:
        pass


def preflight(checks=CHECKS, files=NEEDED_FILES) -> bool:
    """Say what we are building with, and stop early with a clear reason if something is missing."""
    say(f'Python {platform.python_version()} ({struct.calcsize("P") * 8}-bit) on {platform.platform()}')
    ok = True
    for name in files:
        if not (ROOT / name).exists():
            say(f'  MISSING FILE {name}. Extract the whole zip, then run build_setup.bat from the extracted folder.')
            ok = False
    for module, hint in checks:
        try:
            found = importlib.import_module(module)
            say(f'  {module} {getattr(found, "__version__", "")}'.rstrip())
        except Exception as exc:
            say(f'  MISSING {module}: {exc}\n    {hint}')
            ok = False
    return ok


def version_file(description: str = 'WDO media downloader', original: str = 'WDO.exe', product: str = 'WDO') -> Path:
    sys.path.insert(0, str(SRC))
    import core
    numbers = [int(part) for part in core.APP_VERSION.split('.') if part.isdigit()][:4]
    numbers += [0] * (4 - len(numbers))
    path = Path(tempfile.mkdtemp(prefix='wdo_version_')) / 'version_info.txt'
    path.write_text(VERSION_TEMPLATE.format(numbers=tuple(numbers), dotted='.'.join(map(str, numbers)),
                                            description=description, original=original, product=product),
                    encoding='utf-8')
    return path


def base_command(name: str = NAME) -> list:
    return [
        sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--noupx', '--windowed', '--name', name,
        # keep PyInstaller's leftovers (work files, .spec) in _build instead of next to the source
        '--distpath', str(DIST), '--workpath', str(BUILD / 'work'), '--specpath', str(BUILD / 'spec'),
        '--icon', str(SRC / 'assets' / 'wdo.ico'),
        '--add-data', f"{SRC / 'assets'}{os.pathsep}assets",
        '--collect-all', 'customtkinter',
        # Pillow loads its Tk bridge by name at run time, which PyInstaller cannot see. Name it explicitly.
        '--collect-submodules', 'PIL', '--hidden-import', 'PIL.ImageTk', '--hidden-import', 'PIL._tkinter_finder',
        '--hidden-import', 'mutagen.id3',
    ]


def option(flags: list, name: str):
    """The value of `--name VALUE` or `--name=VALUE` on the command line; None when the option is not there."""
    for position, flag in enumerate(flags):
        if flag == name:
            return flags[position + 1] if position + 1 < len(flags) else ''
        if flag.startswith(name + '='):
            return flag[len(name) + 1:]
    return None


def valid_repo(text) -> bool:
    return bool(REPO_PATTERN.fullmatch(str(text or '')))


def app_version() -> str:
    match = re.search(r"^APP_VERSION\s*=\s*'([^']+)'", (SRC / 'core.py').read_text(encoding='utf-8'), re.MULTILINE)
    return match.group(1) if match else ''


def check_tag(tag: str) -> str:
    """'' when the release tag (v1.3.0) and APP_VERSION agree, otherwise a message that says what to do."""
    version = app_version()
    if version and re.fullmatch(r'[vV]?' + re.escape(version), tag.strip()):
        return ''
    return (f"The release tag '{tag}' does not match APP_VERSION '{version}' in src\\core.py. Installed copies would be "
            f"offered this release again and again. Make them agree (the tag is a v plus the version, here v{version}) "
            f"and try again.")


def bake_repo(repo: str) -> Path:
    """Write the repository name into a small file that goes inside the app, so installed copies know where updates live."""
    BUILD.mkdir(parents=True, exist_ok=True)
    path = BUILD / REPO_FILE
    path.write_text(repo + '\n', encoding='utf-8')
    return path


def updater_default_repo() -> str:
    match = re.search(r"^REPO\s*=\s*'([^']*)'", (SRC / 'updater.py').read_text(encoding='utf-8'), re.MULTILINE)
    return match.group(1) if match else ''


def variants(only_folder: bool = False, repo_file=None) -> list:
    """The app, best build first. Each later build drops something that could be the cause if an earlier one would not start."""
    # app.py imports updater inside a try block, so name it explicitly: a build must never quietly leave it out
    base, app = base_command() + ['--hidden-import', 'updater'], [str(SRC / 'app.py')]
    if repo_file:
        base += ['--add-data', f'{repo_file}{os.pathsep}.']          # the update address, next to the code
    version = ['--version-file', str(version_file())]
    splash = ['--splash', str(HERE / 'splash.png')]
    ext = '.exe' if os.name == 'nt' else ''
    single, folder = DIST / f'{NAME}{ext}', DIST / NAME / f'{NAME}{ext}'
    steps = [
        ('single file with splash screen', base + ['--onefile'] + version + splash + app, single),
        ('single file', base + ['--onefile'] + version + app, single),
        ('single file, no extras', base + ['--onefile'] + app, single),
        ('folder', base + ['--onedir'] + app, folder),
    ]
    return steps[-1:] if only_folder else steps


def installer_variants(payload: Path, is_folder: bool) -> list:
    """The installer carries the finished app inside it (a single exe, or the whole folder of a folder build)."""
    base = base_command(SETUP_NAME) + ['--add-data', f"{payload}{os.pathsep}{'payload/WDO' if is_folder else 'payload'}"]
    app = [str(SRC / 'installer.py')]
    version = ['--version-file', str(version_file('WDO Setup', f'{SETUP_NAME}.exe', 'WDO Setup'))]
    splash = ['--splash', str(HERE / 'splash_setup.png')]
    exe = DIST / f"{SETUP_NAME}{'.exe' if os.name == 'nt' else ''}"
    return [
        ('setup with splash screen', base + ['--onefile'] + version + splash + app, exe),
        ('setup', base + ['--onefile'] + version + app, exe),
        ('setup, no extras', base + ['--onefile'] + app, exe),
    ]


def run_build(cmd: list) -> bool:
    say('$ ' + ' '.join(cmd), echo=False)
    try:
        proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                encoding='utf-8', errors='replace')
    except OSError as exc:
        say(f'Could not start PyInstaller: {exc}')
        return False
    quiet = 0
    for raw in proc.stdout:
        line = raw.rstrip()
        loud = any(word in line for word in LOUD)
        say(line, echo=loud)
        if not loud:
            quiet += 1
            if quiet % 25 == 0:
                print('.', end='', flush=True)
    print()
    return proc.wait() == 0


def run_selftest(exe: Path) -> tuple:
    """Start an exe in test mode. Returns ('ok' | 'plain' | 'crash' | 'silent', details)."""
    if os.name != 'nt':
        return 'ok', 'skipped: the start-up test only runs on Windows'
    result = Path(tempfile.mkdtemp()) / 'selftest.txt'
    say(f'Starting {Path(exe).name} in test mode (a window flashes for a few seconds)...')
    note = ''
    try:
        done = subprocess.run([str(exe), '--selftest', str(result)], timeout=120)
        note = f'exit code {done.returncode}'
    except subprocess.TimeoutExpired:
        note = 'it did not finish within 2 minutes'
    except OSError as exc:
        note = str(exc)
    text = result.read_text(encoding='utf-8') if result.exists() else ''
    first, _, rest = text.partition('\n')
    if first == 'OK':
        return 'ok', rest
    if first == 'OK-PLAIN':
        return 'plain', rest
    if first == 'FAIL':
        return 'crash', rest
    return 'silent', note


def run_installer_test(exe: Path) -> tuple:
    """The setup must open, install the app into a temporary folder, the installed app must open, and the
    uninstaller must remove it again. Nothing is registered with Windows and no shortcuts are made."""
    status, detail = run_selftest(exe)
    if status not in ('ok', 'plain') or os.name != 'nt':
        return status, detail
    folder = Path(tempfile.mkdtemp(prefix='wdo_install_test_'))
    target = folder / NAME
    try:
        say('Testing a real install into a temporary folder...')
        try:
            done = subprocess.run([str(exe), '--silent', '--dir', str(target), '--no-desktop', '--no-components',
                                   '--no-launch', '--no-register'], timeout=300)
        except (subprocess.TimeoutExpired, OSError) as exc:
            return 'crash', f'The silent install did not complete: {exc}'
        installed = target / f'{NAME}.exe'
        if done.returncode != 0 or not installed.exists():
            return 'crash', (f'The silent install failed (exit code {done.returncode}). '
                             r'Details: %LOCALAPPDATA%\WDO\logs\setup.log')
        opened, why = run_selftest(installed)
        if opened not in ('ok', 'plain'):
            return 'crash', f'The installed {NAME}.exe does not open: {why}'
        uninstaller = target / 'uninstall.exe'
        if not uninstaller.exists():
            return 'crash', 'The installer did not add an uninstaller.'
        say('Testing the uninstaller...')
        subprocess.run([str(uninstaller), '--uninstall', '--silent', '--no-register', '--dir', str(target)],
                       timeout=120)
        for _ in range(120):                         # it hands over to a temporary copy of itself, so wait for it
            if not target.exists():
                break
            time.sleep(0.5)
        if target.exists():
            return 'crash', 'The uninstaller did not remove the install folder.'
        return status, detail
    except (subprocess.TimeoutExpired, OSError) as exc:
        return 'crash', f'The install test failed: {exc}'
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def clean_outputs(name: str = NAME) -> None:
    shutil.rmtree(DIST / name, ignore_errors=True)
    for file in (f'{name}.exe', name):
        try:
            (DIST / file).unlink()
        except OSError:
            pass


def build_ladder(steps, build=run_build, test=run_selftest, clean=clean_outputs) -> tuple:
    """Try each build in turn. Stop at the first that passes its start-up test. Returns (passed, exe, label)."""
    for label, cmd, exe in steps:
        say(f'\n=== {label} ===')
        clean()
        if not build(cmd):
            say('The build itself failed. Trying a simpler one...')
            continue
        status, detail = test(exe)
        if status in ('ok', 'plain'):
            if detail.strip():
                say(detail.strip())
            say('Start-up test passed.' if status == 'ok' else
                'Start-up test passed, but pictures could not load, so WDO will use plain buttons.')
            return True, exe, label
        if status == 'crash':
            say('This build fails inside its own code. A simpler build would fail the same way.')
            say('Please send this text:\n')
            say(detail.strip())
            clean()
            return False, None, label
        say(f'The exe did not start at all ({detail}). Antivirus or SmartScreen may be blocking it. '
            'Trying a simpler build...')
    clean()
    return False, None, ''


def publish(setup_exe, app_exe, app_is_folder: bool, portable: bool) -> list:
    """Copy the finished files to release/, replacing any older ones. Returns the paths that were written."""
    RELEASE.mkdir(parents=True, exist_ok=True)
    for old in (f'{SETUP_NAME}.exe', SETUP_NAME, 'WDO-portable.exe', 'WDO-portable'):
        target = RELEASE / old
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        elif target.exists():
            target.unlink()
    written = []
    if setup_exe is not None:
        written.append(Path(shutil.copy2(setup_exe, RELEASE / Path(setup_exe).name)))
    if portable:
        if app_is_folder:
            shutil.copytree(Path(app_exe).parent, RELEASE / 'WDO-portable')
            written.append(RELEASE / 'WDO-portable')
        else:
            written.append(Path(shutil.copy2(app_exe, RELEASE / f'WDO-portable{Path(app_exe).suffix}')))
    return written


def main() -> None:
    flags = sys.argv[1:]
    BUILD.mkdir(parents=True, exist_ok=True)
    LOG.write_text('', encoding='utf-8')
    say(f'WDO build, {time.ctime()}')
    tag = option(flags, '--expect-tag')
    if tag is not None:
        problem = check_tag(tag)
        if problem:
            say(problem)
            sys.exit(2)
        say(f'The release tag {tag} matches the version in the code ({app_version()}).')
    repo = option(flags, '--repo')
    if repo is not None and not valid_repo(repo):
        say("--repo must look like yourname/WDO: the GitHub name, a slash, the repository name.")
        sys.exit(2)
    repo_file = bake_repo(repo) if repo else None
    if repo:
        os.environ['WDO_EXPECT_REPO'] = repo                         # the start-up test then checks it really is inside the app
        say(f'Updates: installed copies will look for new versions at github.com/{repo}.')
    else:
        os.environ.pop('WDO_EXPECT_REPO', None)
        fallback = updater_default_repo()
        say(f'Updates: installed copies will look at github.com/{fallback} (set in updater.py).' if fallback else
            'Updates: switched off in this build. Add --repo yourname/WDO to switch them on.')
    if not preflight():
        say('\nFix the problems above, then run build_setup.bat again.')
        sys.exit(2)
    if os.name != 'nt':
        say('Note: PyInstaller builds for the system it runs on. Run this on Windows to get an .exe.')

    passed, exe, label = build_ladder(variants(only_folder='--folder' in flags, repo_file=repo_file))
    if not passed:
        say(f'\nNo build of the app could be made to open. Please send {LOG}.')
        sys.exit(2)
    say(f'\nThe app is ready ({label}): {exe}')
    if '--no-setup' in flags:
        files = publish(None, exe, label == 'folder', portable=True)
        say(f'Skipped the installer (--no-setup).\n  Portable app: {files[0]}')
        return

    is_folder = label == 'folder'
    payload = DIST / NAME if is_folder else exe
    ok, setup_exe, setup_label = build_ladder(installer_variants(payload, is_folder), test=run_installer_test,
                                              clean=lambda: clean_outputs(SETUP_NAME))
    if not ok:
        say(f'\nThe app works ({exe}) but the installer could not be made to pass its test. '
            f'Please send {LOG}.')
        sys.exit(3)
    files = publish(setup_exe, exe, is_folder, portable='--portable' in flags)
    say('\nDone. The release folder now has:')
    for path in files:
        say(f'  {path.name}')
    say('WDO-Setup.exe is the one file to share. Everything else is created by it.')


if __name__ == '__main__':
    main()
