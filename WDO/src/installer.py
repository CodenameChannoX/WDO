"""WDO Setup: installs WDO for the current user (no administrator rights), adds shortcuts and an uninstaller,
and downloads the tools WDO needs. The same exe, run as uninstall.exe, removes everything again.

    WDO-Setup.exe                  the setup wizard
    WDO-Setup.exe --silent         no window. Options: --dir PATH  --no-desktop  --no-components  --no-launch
    uninstall.exe --uninstall      the uninstall wizard (--silent for none, --purge also deletes settings and tools)
"""
import ctypes
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

APP_NAME = 'WDO'
PUBLISHER = 'codenamechannox'
UNINSTALL_KEY = r'Software\Microsoft\Windows\CurrentVersion\Uninstall\WDO'
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
DETACHED = getattr(subprocess, 'DETACHED_PROCESS', 0) | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)


def fresh_start_env() -> dict:
    """The environment for starting another program from this one. A one-file PyInstaller program leaves notes about
    its temporary folder in environment variables, and a program started with those notes can try to use that folder,
    which disappears as soon as this program closes. So the notes are left out (of the copy, never of our own)."""
    env = {key: value for key, value in os.environ.items() if key != '_MEIPASS2' and not key.startswith('_PYI_')}
    env['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
    return env

# A windowed exe has no console. Give libraries harmless streams to write to.
for _name in ('stdout', 'stderr'):
    if getattr(sys, _name) is None:
        setattr(sys, _name, open(os.devnull, 'w'))


def selftest_target():
    """`WDO-Setup.exe --selftest FILE` opens the window briefly, visits every page and writes the result to FILE."""
    if '--selftest' in sys.argv:
        i = sys.argv.index('--selftest')
        return sys.argv[i + 1] if i + 1 < len(sys.argv) else ''
    return None


def close_splash() -> None:
    try:
        import pyi_splash
        pyi_splash.close()
    except Exception:
        pass


def report_crash(text: str) -> None:
    """A windowed exe has no console, so a start-up error would vanish. Save it and show it."""
    close_splash()
    target = selftest_target()
    if os.environ.get('WDO_DATA_DIR'):
        folder = Path(os.environ['WDO_DATA_DIR'])
    elif sys.platform.startswith('win'):
        folder = Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'WDO'
    else:
        folder = Path.home() / '.local' / 'share' / 'wdo'
    try:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'setup-crash.log').write_text(text, encoding='utf-8')
    except Exception:
        pass
    if target:
        try:
            Path(target).write_text('FAIL\n' + text, encoding='utf-8')
        except Exception:
            pass
    elif target is None and sys.platform.startswith('win'):
        try:
            ctypes.windll.user32.MessageBoxW(
                0, f'WDO Setup could not start.\n\n{text[-1500:]}\n\nThe same text is saved in:\n{folder}\\setup-crash.log',
                'WDO Setup', 0x10)
        except Exception:
            pass


_MUTEX = None


def already_running(mutex_name: str, window_title: str) -> bool:
    """True if another copy of this window is open (it is brought to the front)."""
    global _MUTEX
    if not sys.platform.startswith('win'):
        return False
    try:
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel.CreateMutexW.restype = ctypes.c_void_p
        _MUTEX = kernel.CreateMutexW(None, False, mutex_name)
        if ctypes.get_last_error() != 183:                    # 183 = ERROR_ALREADY_EXISTS
            return False
        user = ctypes.WinDLL('user32', use_last_error=True)
        hwnd = user.FindWindowW(None, window_title)
        if hwnd:
            user.ShowWindow(hwnd, 9)
            user.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


try:
    import tkinter
    from tkinter import filedialog, messagebox

    import customtkinter as ctk
    from PIL import Image

    import core
    from theme import (BODY, CAPTION_INK, INK, LIMB, LIMB_HI, MUTED_INK, RED, SCREEN, SCREEN_DARK, SCREEN_EDGE, TONE,
                       style_titlebar)
except Exception:
    report_crash(traceback.format_exc())
    sys.exit(1)

ASSETS = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent)) / 'assets'
CREDIT = 'made by codenamechannox'


# --------------------------------------------------------------------------- #
# Everything that touches Windows itself (tests replace this with a fake)
# --------------------------------------------------------------------------- #
class WindowsSystem:
    def default_dir(self) -> Path:
        return Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local') / 'Programs' / APP_NAME

    def start_menu_dir(self) -> Path:
        base = Path(os.environ.get('APPDATA') or Path.home() / 'AppData' / 'Roaming')
        return base / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs'

    def desktop_dir(self) -> Path:
        try:                                              # asks Windows, so a OneDrive-redirected desktop works
            buffer = ctypes.create_unicode_buffer(260)
            ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buffer)     # CSIDL_DESKTOPDIRECTORY
            if buffer.value:
                return Path(buffer.value)
        except Exception:
            pass
        return Path.home() / 'Desktop'

    def existing_install(self) -> Optional[dict]:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as key:
                return {'dir': Path(winreg.QueryValueEx(key, 'InstallLocation')[0]),
                        'version': winreg.QueryValueEx(key, 'DisplayVersion')[0]}
        except Exception:
            return None

    def write_uninstall_entry(self, values: dict) -> None:
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY, 0, winreg.KEY_WRITE) as key:
            for name, value in values.items():
                kind = winreg.REG_DWORD if isinstance(value, int) else winreg.REG_SZ
                winreg.SetValueEx(key, name, 0, kind, value)

    def remove_uninstall_entry(self) -> None:
        try:
            import winreg
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
        except Exception:
            pass

    def create_shortcut(self, lnk: Path, target: Path, workdir: Path, description: str) -> bool:
        lnk.parent.mkdir(parents=True, exist_ok=True)

        def ps(text) -> str:                              # PowerShell single quotes are doubled, nothing else is special
            return str(text).replace("'", "''")
        script = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{ps(lnk)}');"
                  f"$s.TargetPath='{ps(target)}';$s.WorkingDirectory='{ps(workdir)}';"
                  f"$s.IconLocation='{ps(target)},0';$s.Description='{ps(description)}';$s.Save()")
        try:
            subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                            '-Command', script], capture_output=True, creationflags=NO_WINDOW, timeout=60)
        except Exception:
            pass
        if lnk.exists():
            return True

        def vb(text) -> str:
            return str(text).replace('"', '""')
        vbs = Path(tempfile.mkdtemp(prefix='wdo_lnk_')) / 'shortcut.vbs'
        vbs.write_text(f'Set s = CreateObject("WScript.Shell").CreateShortcut("{vb(lnk)}")\n'
                       f's.TargetPath = "{vb(target)}"\ns.WorkingDirectory = "{vb(workdir)}"\n'
                       f's.IconLocation = "{vb(target)},0"\ns.Description = "{vb(description)}"\ns.Save\n',
                       encoding='utf-16')
        try:
            subprocess.run(['cscript.exe', '//nologo', str(vbs)], capture_output=True, creationflags=NO_WINDOW,
                           timeout=60)
        except Exception:
            pass
        return lnk.exists()

    def is_locked(self, path: Path) -> bool:
        """True if the file is in use: Windows will not let a running exe be opened for writing."""
        try:
            with open(path, 'ab'):
                return False
        except PermissionError:
            return True
        except OSError:
            return False

    def is_running(self) -> bool:
        try:
            done = subprocess.run(['tasklist', '/FI', f'IMAGENAME eq {APP_NAME}.exe', '/FO', 'CSV', '/NH'],
                                  capture_output=True, text=True, creationflags=NO_WINDOW, timeout=30)
            return f'"{APP_NAME}.exe"'.lower() in (done.stdout or '').lower()
        except Exception:
            return False

    def close_running(self) -> bool:
        """Ask WDO to close, then insist. True once it is gone."""
        for flags in ([], ['/F']):
            if not self.is_running():
                return True
            try:
                subprocess.run(['taskkill', '/IM', f'{APP_NAME}.exe', '/T', *flags], capture_output=True,
                               creationflags=NO_WINDOW, timeout=30)
            except Exception:
                pass
            for _ in range(20):
                time.sleep(0.25)
                if not self.is_running():
                    return True
        return not self.is_running()

    def launch(self, exe: Path) -> None:
        subprocess.Popen([str(exe)], cwd=str(exe.parent), creationflags=DETACHED, close_fds=True, env=fresh_start_env(),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def delete_later(self, path: Path) -> None:
        """A running exe cannot delete itself: hand the job to a command that waits a few seconds first."""
        command = f'ping -n 4 127.0.0.1 >nul & del /f /q "{path}" & rmdir "{path.parent}"'
        subprocess.Popen(f'cmd.exe /c "{command}"', creationflags=NO_WINDOW | DETACHED, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# --------------------------------------------------------------------------- #
# Installing
# --------------------------------------------------------------------------- #
class InstallError(Exception):
    pass


@dataclass
class Plan:
    dir: Path
    desktop: bool = True          # desktop shortcut
    components: bool = True       # download yt-dlp, Deno and ffmpeg now
    register: bool = True         # registry entry + shortcuts (the build's test run turns this off)
    launch: bool = True
    silent: bool = False
    purge: bool = False           # uninstall only: also delete settings and downloaded tools


@dataclass
class Result:
    ok: bool = True
    exe: Optional[Path] = None
    notes: list = field(default_factory=list)
    errors: list = field(default_factory=list)


def payload_dir() -> Path:
    if getattr(sys, 'frozen', False):
        return Path(sys._MEIPASS) / 'payload'
    return Path(os.environ.get('WDO_PAYLOAD') or Path(__file__).resolve().parent.parent / '_build' / 'dist')


def find_payload(base: Path) -> Optional[tuple]:
    """('file', WDO.exe) for a single-file app, ('folder', WDO/) for a folder build, or None."""
    if (base / 'WDO.exe').is_file():
        return 'file', base / 'WDO.exe'
    if (base / 'WDO' / 'WDO.exe').is_file():
        return 'folder', base / 'WDO'
    return None


def is_ours(folder: Path) -> bool:
    return (folder / 'WDO.exe').exists() or (folder / 'uninstall.exe').exists()


def safe_install_dir(folder: Path) -> Path:
    """Never scatter files into someone else's folder: a non-empty folder that is not a WDO install gets a WDO subfolder."""
    folder = Path(folder)
    if folder.exists() and any(folder.iterdir()) and not is_ours(folder):
        return folder / APP_NAME
    return folder


def copy_payload(payload: tuple, dest: Path, report: Callable[[float, str], None]) -> None:
    kind, source = payload
    if kind == 'file':
        files = [(source, Path('WDO.exe'))]
    else:
        files = [(p, p.relative_to(source)) for p in sorted(source.rglob('*')) if p.is_file()]
    total = sum(p.stat().st_size for p, _ in files) or 1
    dest.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(dest / '_internal', ignore_errors=True)       # a folder build's runtime is replaced as a whole
    done = 0
    for src, rel in files:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + '.new')
        try:
            with open(src, 'rb') as reader, open(part, 'wb') as writer:
                while True:
                    chunk = reader.read(1 << 20)
                    if not chunk:
                        break
                    writer.write(chunk)
                    done += len(chunk)
                    report(done / total, f'Copying {rel.name}')
            for attempt in range(8):                            # antivirus can hold a freshly written file for a moment
                try:
                    os.replace(part, target)
                    break
                except PermissionError:
                    if attempt == 7:
                        raise
                    time.sleep(0.4)
        except PermissionError as exc:
            try:
                part.unlink()
            except OSError:
                pass
            raise InstallError(f'Could not replace {rel.name}. Is WDO still running? ({exc})') from exc


def install_components(report: Callable[[float, str], None], tools_factory=None) -> list:
    """Download yt-dlp, Deno and ffmpeg into WDO's own data folder (not next to the app). Returns a list of problems."""
    fractions = {'yt-dlp': 0.0, 'Deno': 0.0, 'ffmpeg': 0.0}

    def on_event(event: dict) -> None:
        if event.get('type') != 'setup':
            return
        tool = event.get('tool')
        if tool in fractions:
            if event.get('state') == 'ok':
                fractions[tool] = 1.0
            elif event.get('fraction') is not None:
                fractions[tool] = max(fractions[tool], float(event['fraction']))
        report(sum(fractions.values()) / len(fractions), f"{tool}: {event.get('text', '')}")

    tools = (tools_factory or core.Tools)(on_event)
    result = tools.ensure(core.load_settings())            # the user's own settings: an update never flips nightly to stable
    return [f'{tool}: {message}' for tool, message in result.get('errors', {}).items()]


def setup_log(text: str) -> None:
    try:
        folder = core.data_dir() / 'logs'
        folder.mkdir(parents=True, exist_ok=True)
        with open(folder / 'setup.log', 'a', encoding='utf-8') as handle:
            handle.write(f'{time.strftime("%Y-%m-%d %H:%M:%S")} {text}\n')
    except Exception:
        pass


def install(plan: Plan, system, payload: tuple, emit: Callable[[dict], None], self_exe=None,
            tools_factory=None) -> Result:
    """Copy the app, add the uninstaller, register it with Windows, fetch the components. Never raises."""
    result = Result()
    steps = [('close', 3), ('files', 35), ('uninstaller', 2), ('register', 5)]
    if plan.components:
        steps.append(('components', 55))
    total = sum(weight for _, weight in steps)
    spans, start = {}, 0
    for name, weight in steps:
        spans[name] = (start / total, weight / total)
        start += weight

    def progress(step: str, fraction: float, text: str = '') -> None:
        base, width = spans[step]
        emit({'type': 'progress', 'fraction': base + width * max(0.0, min(1.0, fraction)), 'text': text})

    def log(text: str, level: str = 'info') -> None:
        setup_log(f'[{level}] {text}')
        emit({'type': 'log', 'text': text, 'level': level})

    exe = plan.dir / 'WDO.exe'
    try:
        progress('close', 0, 'Checking that WDO is closed...')
        if exe.exists() and system.is_locked(exe):                # only when this very file is about to be replaced
            log('WDO is running. Closing it...', 'warn')
            if not system.close_running():
                raise InstallError('WDO is still running. Close it, then run Setup again.')
        progress('close', 1)

        log(f'Installing to {plan.dir}')
        copy_payload(payload, plan.dir, lambda fraction, text: progress('files', fraction, text))
        if not exe.exists():
            raise InstallError('The program file was not written. The disk may be full or protected.')
        result.exe = exe

        progress('uninstaller', 0, 'Adding the uninstaller...')
        uninstaller: Optional[Path] = plan.dir / 'uninstall.exe'
        if self_exe and Path(self_exe).is_file():
            shutil.copy2(self_exe, uninstaller)
        else:
            uninstaller = None
            result.notes.append('No uninstaller was added.')
        progress('uninstaller', 1)

        if plan.register:
            progress('register', 0, 'Adding WDO to Start and to Installed apps...')
            try:
                size_kb = sum(p.stat().st_size for p in plan.dir.rglob('*') if p.is_file()) // 1024
                values = {'DisplayName': APP_NAME, 'DisplayVersion': core.APP_VERSION, 'Publisher': PUBLISHER,
                          'DisplayIcon': f'"{exe}",0', 'InstallLocation': str(plan.dir), 'NoModify': 1, 'NoRepair': 1,
                          'EstimatedSize': int(size_kb), 'InstallDate': time.strftime('%Y%m%d')}
                if uninstaller:
                    values['UninstallString'] = f'"{uninstaller}" --uninstall'
                    values['QuietUninstallString'] = f'"{uninstaller}" --uninstall --silent'
                system.write_uninstall_entry(values)
            except Exception as exc:
                result.notes.append(f"Could not add WDO to Installed apps ({exc}).")
            links = [system.start_menu_dir() / f'{APP_NAME}.lnk']
            if plan.desktop:
                links.append(system.desktop_dir() / f'{APP_NAME}.lnk')
            for lnk in links:
                try:
                    if not system.create_shortcut(lnk, exe, plan.dir, 'WDO media downloader'):
                        result.notes.append(f'Could not create the shortcut {lnk.name} in {lnk.parent.name}.')
                except Exception as exc:
                    result.notes.append(f'Could not create the shortcut {lnk.name} ({exc}).')
        progress('register', 1)

        if plan.components:
            log('Downloading yt-dlp, Deno and ffmpeg (about 130 MB)...')
            try:
                problems = install_components(lambda fraction, text: progress('components', fraction, text), tools_factory)
            except Exception as exc:
                problems = [str(exc)]
            for problem in problems:
                result.notes.append(f'{problem}. WDO will try again the first time it starts.')
        progress('components' if plan.components else 'register', 1, 'Done')
    except InstallError as exc:
        result.ok = False
        result.errors.append(str(exc))
        log(str(exc), 'err')
    except Exception as exc:
        result.ok = False
        result.errors.append(f'Unexpected error: {exc}')
        setup_log(traceback.format_exc())
        log(f'Unexpected error: {exc}', 'err')
    for note in result.notes:
        log(note, 'warn')
    emit({'type': 'progress', 'fraction': 1.0 if result.ok else 0.0, 'text': 'Done' if result.ok else 'Failed'})
    return result


# --------------------------------------------------------------------------- #
# Uninstalling
# --------------------------------------------------------------------------- #
def _looks_safe_to_delete(folder: Path) -> bool:
    folder = Path(folder)
    return len(folder.parts) >= 3 and is_ours(folder) and folder != Path.home()


def uninstall(install_dir: Path, system, emit: Callable[[dict], None], remove_data: bool = False,
              register: bool = True) -> Result:
    """Remove shortcuts, the Installed-apps entry and the program files. Never raises."""
    result = Result()

    def progress(fraction: float, text: str) -> None:
        emit({'type': 'progress', 'fraction': fraction, 'text': text})

    def log(text: str, level: str = 'info') -> None:
        setup_log(f'[{level}] {text}')
        emit({'type': 'log', 'text': text, 'level': level})

    install_dir = Path(install_dir)
    try:
        progress(0.05, 'Checking that WDO is closed...')
        installed_exe = install_dir / f'{APP_NAME}.exe'
        if installed_exe.exists() and system.is_locked(installed_exe) and not system.close_running():
            raise InstallError('WDO is still running. Close it, then run the uninstaller again.')
        if register:
            progress(0.2, 'Removing shortcuts...')
            for lnk in (system.start_menu_dir() / f'{APP_NAME}.lnk', system.desktop_dir() / f'{APP_NAME}.lnk'):
                try:
                    lnk.unlink()
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    result.notes.append(f'Could not remove {lnk}: {exc}')
            progress(0.35, 'Removing WDO from Installed apps...')
            system.remove_uninstall_entry()
        progress(0.5, 'Deleting program files...')
        if install_dir.exists():                                  # already gone? then there is nothing to do
            if not _looks_safe_to_delete(install_dir):
                raise InstallError(f'Refusing to delete {install_dir}: it does not look like a WDO install.')
            for attempt in range(6):                              # antivirus can hold a file for a moment
                shutil.rmtree(install_dir, ignore_errors=True)
                if not install_dir.exists():
                    break
                time.sleep(0.5)
            if install_dir.exists():
                result.notes.append(f'Some files in {install_dir} could not be deleted. You can delete the folder yourself.')
        if remove_data:
            progress(0.8, 'Deleting settings and downloaded tools...')
            data = core.data_dir()
            if data.name.lower() in ('wdo',):
                shutil.rmtree(data, ignore_errors=True)
        progress(1.0, 'Done')
    except InstallError as exc:
        result.ok = False
        result.errors.append(str(exc))
        log(str(exc), 'err')
    except Exception as exc:
        result.ok = False
        result.errors.append(f'Unexpected error: {exc}')
        setup_log(traceback.format_exc())
        log(f'Unexpected error: {exc}', 'err')
    for note in result.notes:
        log(note, 'warn')
    return result


def installed_here(self_exe: Path, install_dir: Path) -> bool:
    try:
        Path(self_exe).resolve().relative_to(Path(install_dir).resolve())
        return True
    except Exception:
        return False


def start_uninstall_stage2(self_exe: Path, install_dir: Path, opts: dict) -> Path:
    """The uninstaller lives in the folder it deletes, so it first runs a copy of itself from the temp folder."""
    folder = Path(tempfile.mkdtemp(prefix='wdo_uninstall_'))
    copy = folder / 'uninstall.exe'
    shutil.copy2(self_exe, copy)
    args = [str(copy), '--uninstall', '--stage2', '--dir', str(install_dir)]
    for flag, key in (('--silent', 'silent'), ('--purge', 'purge')):
        if opts.get(key):
            args.append(flag)
    if not opts.get('register', True):
        args.append('--no-register')
    subprocess.Popen(args, close_fds=True, creationflags=DETACHED, env=fresh_start_env(), stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return copy


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
def parse_args(argv: list) -> dict:
    opts = dict(silent=False, dir=None, desktop=True, components=True, register=True, launch=True, uninstall=False,
                stage2=False, purge=False, selftest=None, payload=None, update=False)
    i = 1
    while i < len(argv):
        arg = argv[i].lower()
        if arg in ('--silent', '/s', '/silent', '/verysilent'):
            opts['silent'] = True
        elif arg == '--dir' and i + 1 < len(argv):
            i += 1
            opts['dir'] = Path(argv[i])
        elif arg == '--payload' and i + 1 < len(argv):
            i += 1
            opts['payload'] = Path(argv[i])
        elif arg == '--selftest':
            opts['selftest'] = argv[i + 1] if i + 1 < len(argv) else ''
            i += 1
        elif arg == '--no-desktop':
            opts['desktop'] = False
        elif arg == '--no-components':
            opts['components'] = False
        elif arg == '--no-register':
            opts['register'] = False
        elif arg == '--no-launch':
            opts['launch'] = False
        elif arg == '--update':                                # started by WDO itself: no questions, nothing else touched
            opts['update'] = True
            opts['desktop'] = False                            # shortcuts stay exactly as they are
            opts['components'] = False                         # WDO looks after its own tools
        elif arg == '--uninstall':
            opts['uninstall'] = True
        elif arg == '--stage2':
            opts['stage2'] = True
        elif arg == '--purge':
            opts['purge'] = True
        i += 1
    return opts


def wait_until_free(system, exe: Path, seconds: float = 12.0, sleep: Callable = time.sleep) -> bool:
    """After 'Update now' the old WDO is already closing itself. Give it a moment to let go of its file, so that
    nobody has to be forced to close."""
    deadline = time.time() + seconds
    while Path(exe).exists() and system.is_locked(exe):
        if time.time() >= deadline:
            return False
        sleep(0.25)
    return True


def run_silent_install(opts: dict, system, self_exe=None) -> int:
    payload = find_payload(opts.get('payload') or payload_dir())
    if payload is None:
        setup_log('[err] This setup file is incomplete: the program is missing.')
        return 3
    existing = system.existing_install()
    target = opts.get('dir') or (existing['dir'] if existing else system.default_dir())
    plan = Plan(dir=safe_install_dir(target), desktop=opts['desktop'], components=opts['components'],
                register=opts['register'], launch=opts['launch'], silent=True)
    exe = plan.dir / 'WDO.exe'
    if opts.get('update'):
        wait_until_free(system, exe)
    result = install(plan, system, payload, lambda event: None, self_exe or sys.executable)
    start = result.exe if result.ok else (exe if opts.get('update') and exe.is_file() else None)   # a failed update restarts the old WDO
    if start and plan.launch:
        try:
            system.launch(start)
        except Exception as exc:
            setup_log(f'[warn] could not start WDO: {exc}')
    return 0 if result.ok else 1


def run_uninstall(opts: dict, system, self_exe=None) -> int:
    self_exe = Path(self_exe or sys.executable)
    existing = system.existing_install()
    install_dir = opts.get('dir') or (self_exe.parent if is_ours(self_exe.parent) else None) or \
        (existing['dir'] if existing else system.default_dir())
    if not opts.get('stage2') and installed_here(self_exe, install_dir):
        start_uninstall_stage2(self_exe, install_dir, opts)
        return 0
    if opts.get('silent'):
        result = uninstall(install_dir, system, lambda event: None, remove_data=opts.get('purge', False),
                           register=opts.get('register', True))
    else:
        result = run_uninstall_gui(install_dir, system, opts)
    if opts.get('stage2') and getattr(sys, 'frozen', False):
        try:
            system.delete_later(self_exe)
        except Exception:
            pass
    return 0 if result is None or result.ok else 1


# --------------------------------------------------------------------------- #
# The windows
# --------------------------------------------------------------------------- #
IMAGES_OK = True       # set once Tk exists. False means "pictures failed to load, use a text face"
PROBE_ERROR = ''


def probe_images() -> bool:
    """Try one picture end to end. In a packaged app this is the usual thing to break (Pillow's Tk bridge)."""
    global PROBE_ERROR
    try:
        from PIL import ImageTk
        ImageTk.PhotoImage(Image.new('RGBA', (4, 4)))
        Image.open(ASSETS / 'face_idle.png').load()
        return True
    except Exception:
        PROBE_ERROR = traceback.format_exc()
        setup_log('Pictures are off: ' + PROBE_ERROR)
        return False


def _mono(size: int, bold: bool = True):
    return ctk.CTkFont(family='Consolas', size=size, weight='bold' if bold else 'normal')


class MiniFace(ctk.CTkLabel):
    """The pixel-art face from the app. Plain text faces if the pictures can't load."""
    _NAMES = ('idle', 'talk1', 'talk2', 'happy', 'sad')
    _TEXT = {'idle': '^ _ ^', 'talk1': '^ o ^', 'talk2': '^ O ^', 'happy': '^ v ^', 'sad': 'T _ T'}

    def __init__(self, master):
        imgs = None
        if IMAGES_OK:
            try:
                imgs = {n: ctk.CTkImage(Image.open(ASSETS / f'face_{n}.png'), size=(60, 42)) for n in self._NAMES}
            except Exception:
                imgs = None
        if imgs:
            super().__init__(master, text='', image=imgs['idle'], width=60, height=42, fg_color='transparent')
        else:
            super().__init__(master, text=self._TEXT['idle'], width=60, height=42, fg_color='transparent',
                             text_color=INK, font=_mono(16))
        self._mf_imgs = imgs or {}
        self._mf_mood = 'idle'
        self._mf_t = 0
        self.after(250, self._mf_tick)

    def set_mood(self, mood: str) -> None:
        self._mf_mood, self._mf_t = mood, 0

    def _mf_tick(self):
        self._mf_t += 1
        mood = self._mf_mood
        frame = ('talk1' if self._mf_t % 2 else 'talk2') if mood == 'busy' else mood if mood in ('happy', 'sad') else 'idle'
        try:
            if self._mf_imgs:
                self.configure(image=self._mf_imgs[frame])
            else:
                self.configure(text=self._TEXT[frame])
            self.after(250, self._mf_tick)
        except tkinter.TclError:
            pass


class SetupWindow(ctk.CTk):
    """The gold window shared by the installer and the uninstaller: header, stacked pages, button bar."""

    def __init__(self, subtitle: str):
        global IMAGES_OK
        ctk.set_appearance_mode('light')
        super().__init__(fg_color=BODY)
        IMAGES_OK = probe_images()
        self.errors = []
        self.current = ''
        self.events = queue.Queue()
        self.pages = {}
        self.title('WDO Setup')
        self.geometry('540x440')
        self.resizable(False, False)
        if sys.platform.startswith('win'):                    # CustomTkinter resets the icon after 200 ms
            self.after(300, lambda: self._safely(self.iconbitmap, str(ASSETS / 'wdo.ico')))
            self.after(350, self._style_titlebar)
            self.after(1500, self._style_titlebar)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        plate = ctk.CTkFrame(self, fg_color=BODY, border_width=4, border_color=INK, corner_radius=20)
        plate.grid(row=0, column=0, sticky='nsew', padx=8, pady=8)
        plate.grid_columnconfigure(0, weight=1)
        plate.grid_rowconfigure(0, weight=1)
        screen = ctk.CTkFrame(plate, fg_color=SCREEN, border_width=4, border_color=INK, corner_radius=12)
        screen.grid(row=0, column=0, sticky='nsew', padx=14, pady=(14, 8))
        screen.grid_columnconfigure(0, weight=1)
        screen.grid_rowconfigure(1, weight=1)
        head = ctk.CTkFrame(screen, fg_color='transparent')
        head.grid(row=0, column=0, sticky='ew', padx=14, pady=(12, 0))
        head.grid_columnconfigure(1, weight=1)
        self.face = MiniFace(head)
        self.face.grid(row=0, column=0, rowspan=2, padx=(0, 12))
        ctk.CTkLabel(head, text='WDO Setup', font=_mono(20), text_color=INK, anchor='w').grid(
            row=0, column=1, sticky='sw')
        ctk.CTkLabel(head, text=subtitle, font=_mono(12, False), text_color=MUTED_INK, anchor='w').grid(
            row=1, column=1, sticky='nw')
        self.body = ctk.CTkFrame(screen, fg_color='transparent')
        self.body.grid(row=1, column=0, sticky='nsew', padx=14, pady=(10, 12))
        self.body.grid_columnconfigure(0, weight=1)
        self.body.grid_rowconfigure(0, weight=1)
        self.bar_frame = ctk.CTkFrame(plate, fg_color='transparent')
        self.bar_frame.grid(row=1, column=0, sticky='ew', padx=18, pady=(0, 10))
        self.bar_frame.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(self.bar_frame, text=CREDIT, font=_mono(11), text_color=CAPTION_INK).grid(
            row=0, column=0, sticky='w')
        self.btn_back = self._button(self.bar_frame, 'Back', self.on_back)
        self.btn_back.grid(row=0, column=1, padx=(0, 6))
        self.btn_next = self._button(self.bar_frame, 'Next', self.on_next, primary=True)
        self.btn_next.grid(row=0, column=2, padx=(0, 6))
        self.btn_cancel = self._button(self.bar_frame, 'Cancel', self.on_cancel)
        self.btn_cancel.grid(row=0, column=3)
        self.after(100, self._poll)
        self.after(200, close_splash)

    @staticmethod
    def _safely(fn, *args):
        try:
            fn(*args)
        except Exception:
            pass

    def _style_titlebar(self):
        style_titlebar(self, BODY, INK, INK)

    def _button(self, parent, text, command, primary=False):
        look = (dict(width=104, fg_color=RED, hover_color='#E8283F', text_color=SCREEN) if primary
                else dict(width=88, fg_color=LIMB, hover_color=LIMB_HI, text_color=INK))
        return ctk.CTkButton(parent, text=text, command=command, height=32, corner_radius=6, border_width=2,
                             border_color=INK, font=_mono(13), **look)

    def _page(self, name: str):
        frame = ctk.CTkFrame(self.body, fg_color='transparent')
        frame.grid(row=0, column=0, sticky='nsew')
        frame.grid_columnconfigure(0, weight=1)
        self.pages[name] = frame
        return frame

    def _text(self, parent, text, row, size=13, bold=False, muted=False, pady=(0, 8)):
        label = ctk.CTkLabel(parent, text=text, font=_mono(size, bold), text_color=MUTED_INK if muted else INK,
                             anchor='w', justify='left', wraplength=470)
        label.grid(row=row, column=0, sticky='w', pady=pady)
        return label

    def _progress_widgets(self, page):
        bar = ctk.CTkProgressBar(page, height=16, corner_radius=2, border_width=2, border_color=INK,
                                 fg_color=SCREEN_EDGE, progress_color=RED)
        bar.set(0)
        bar.grid(row=0, column=0, sticky='ew', pady=(4, 6))
        status = self._text(page, 'Starting...', 1, size=12)
        logbox = ctk.CTkTextbox(page, height=96, font=_mono(12, False), wrap='word', state='disabled',
                                fg_color=SCREEN_DARK, border_width=2, border_color=INK, text_color=INK, corner_radius=4)
        logbox.grid(row=2, column=0, sticky='ew')
        for tag, color in TONE.items():
            logbox.tag_config(tag, foreground=color)
        return bar, status, logbox

    def show(self, name: str) -> None:
        self.current = name
        self.pages[name].tkraise()
        self._sync()

    def _log(self, text: str, level: str = 'info') -> None:
        self.logbox.configure(state='normal')
        self.logbox.insert('end', text + '\n', level if level in TONE else 'info')
        self.logbox.see('end')
        self.logbox.configure(state='disabled')

    def _fit_window(self):
        """Size the window to its content so nothing is cut off, whatever the fonts and display scaling."""
        try:
            self.update_idletasks()
            scale = float(self._get_window_scaling())
            width, height = round(self.winfo_reqwidth() / scale), round(self.winfo_reqheight() / scale)
            if 480 <= width <= 700 and 380 <= height <= 720:
                self.geometry(f'{width}x{height}')
        except Exception:
            pass

    def report_callback_exception(self, exc, val, tb):
        text = ''.join(traceback.format_exception(exc, val, tb))
        self.errors.append(text)
        setup_log('[error] ' + text)

    def _poll(self):
        try:
            while True:
                self.on_event(self.events.get_nowait())
        except queue.Empty:
            pass
        try:
            self.after(100, self._poll)
        except tkinter.TclError:
            pass

    # the start-up test: visit every page, then quit
    def _selftest_step(self, n: int) -> None:
        steps = self._selftest_steps()
        if n >= len(steps):
            close_splash()
            self.update_idletasks()
            bottom = self.bar_frame.winfo_rooty() + self.bar_frame.winfo_height()
            if bottom > self.winfo_rooty() + self.winfo_height() + 2:
                self.errors.append('The button bar is cut off at this window size.')
            self.destroy()
            return
        try:
            steps[n]()
        except Exception:
            self.errors.append(traceback.format_exc())
        self.after(200, self._selftest_step, n + 1)


class Wizard(SetupWindow):
    """Welcome > options > installing > finished."""

    def __init__(self, system, payload, self_exe, existing=None, opts=None, selftest=None):
        super().__init__('Updating WDO' if (opts or {}).get('update') and selftest is None else 'Install WDO for your Windows account')
        self.system, self.payload, self.self_exe = system, payload, self_exe
        self.existing, self.opts = existing, opts or {}
        self.updating = bool(self.opts.get('update')) and payload is not None and selftest is None
        self.working = False
        self.result = None
        self.plan = None
        self._build_pages()
        self._fit_window()
        self.protocol('WM_DELETE_WINDOW', self.on_cancel)
        self.show('welcome')
        if selftest is not None:
            self.after(600, self._selftest_step, 0)
        elif self.updating:
            self._begin_update()

    def _build_pages(self):
        welcome = self._page('welcome')
        self._text(welcome, 'Welcome to WDO', 0, size=16, bold=True)
        self._text(welcome, 'Paste a YouTube, YouTube Music or Spotify link and get MP3 or MP4 files.', 1)
        self._text(welcome, 'One click installs it for your Windows account. No administrator password is needed.', 2)
        note = ''
        if self.payload is None:
            note = 'This setup file is incomplete: the program is missing. Download it again.'
        elif self.existing:
            note = f"WDO {self.existing.get('version', '')} is already installed. Setup will update it."
        self.welcome_note = self._text(welcome, note, 3, muted=self.payload is not None)
        self._text(welcome, 'Want a different folder, or no desktop shortcut? Choose Options.', 4, size=12, muted=True)

        options = self._page('options')
        self._text(options, 'Install to', 0, size=12, muted=True, pady=(0, 2))
        row = ctk.CTkFrame(options, fg_color='transparent')
        row.grid(row=1, column=0, sticky='ew', pady=(0, 10))
        row.grid_columnconfigure(0, weight=1)
        default = self.opts.get('dir') or (self.existing['dir'] if self.existing else self.system.default_dir())
        self.dir_entry = ctk.CTkEntry(row, font=_mono(12, False), fg_color=SCREEN_DARK, border_color=INK,
                                      text_color=INK, corner_radius=4)
        self.dir_entry.insert(0, str(default))
        self.dir_entry.grid(row=0, column=0, sticky='ew', padx=(0, 8))
        self._button(row, 'Browse', self._browse).grid(row=0, column=1)
        box = dict(font=_mono(13, False), text_color=INK, fg_color=RED, hover_color='#E8283F', border_color=INK)
        self.desktop_box = ctk.CTkCheckBox(options, text='Create a desktop shortcut', **box)
        self.desktop_box.grid(row=2, column=0, sticky='w', pady=(0, 8))
        self.desktop_box.select()
        self.components_box = ctk.CTkCheckBox(options, text='Download the tools WDO needs now (about 130 MB)', **box)
        self.components_box.grid(row=3, column=0, sticky='w', pady=(0, 8))
        self.components_box.select()
        self._text(options, f'yt-dlp, Deno and ffmpeg are kept in {core.data_dir()}, apart from the app, and '
                            'update themselves.', 4, size=12, muted=True)

        self.bar, self.status, self.logbox = self._progress_widgets(self._page('install'))

        done = self._page('done')
        self.done_title = self._text(done, '', 0, size=16, bold=True)
        self.done_text = self._text(done, '', 1)

    def _sync(self):
        """Welcome: [Options] [Install]. Options: [Back] [Install]. Done: [Start WDO] [Close] (just [Close] after a failure)."""
        page = self.current
        broken = self.payload is None
        ok = bool(self.result and self.result.ok)
        if page in ('install', 'done'):
            self.btn_back.grid_remove()
        else:
            self.btn_back.grid()
            self.btn_back.configure(text='Options' if page == 'welcome' else 'Back',
                                    state='disabled' if (page == 'welcome' and broken) else 'normal')
        if page == 'done':
            self.btn_next.configure(text='Start WDO' if ok else 'Close', state='normal')
            self.btn_cancel.configure(text='Close', state='normal' if ok else 'disabled')
        else:
            self.btn_next.configure(text='Install', state='disabled' if (page == 'install' or (page == 'welcome' and broken)) else 'normal')
            self.btn_cancel.configure(text='Cancel', state='normal' if page in ('welcome', 'options') else 'disabled')

    def _browse(self):
        chosen = filedialog.askdirectory(initialdir=self.dir_entry.get() or str(Path.home()))
        if chosen:
            self.dir_entry.delete(0, 'end')
            self.dir_entry.insert(0, str(Path(chosen)))

    def on_back(self):
        if self.current == 'welcome' and self.payload is not None:
            self.show('options')
        elif self.current == 'options':
            self.show('welcome')

    def on_next(self):
        if self.current in ('welcome', 'options'):
            self.start_install()                                   # the Options page is optional: the defaults are already set
        elif self.current == 'done':
            self.finish()

    def on_cancel(self):
        if self.working:
            messagebox.showinfo('WDO Setup', 'Setup is still working. Please wait a moment.')
            return
        if self.updating and self.result and self.result.ok:
            self.finish()                                          # however they close it, the app they were using comes back
            return
        self.destroy()

    def _begin_update(self):
        """Started by WDO itself: no questions. Same folder, shortcuts as they are, the tools left to WDO."""
        self.desktop_box.deselect()
        self.components_box.deselect()
        self.start_install()

    def start_install(self):
        raw = self.dir_entry.get().strip()
        folder = Path(os.path.expandvars(raw)).expanduser() if raw else None
        if folder is None or not folder.is_absolute() or len(folder.parts) < 2:
            messagebox.showerror('WDO Setup', 'Choose a full folder path, for example '
                                              f'{self.system.default_dir()}')
            return
        self.plan = Plan(dir=safe_install_dir(folder), desktop=bool(self.desktop_box.get()),
                         components=bool(self.components_box.get()))
        self.working = True
        self.bar.set(0)
        self.face.set_mood('busy')
        self.show('install')
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self):
        if self.updating:
            wait_until_free(self.system, self.plan.dir / 'WDO.exe')
        result = install(self.plan, self.system, self.payload, self.events.put, self.self_exe)
        self.events.put({'type': 'done', 'result': result})

    def on_event(self, event: dict):
        if event['type'] == 'progress':
            self.bar.set(event['fraction'])
            if event.get('text'):
                self.status.configure(text=event['text'][:70])
        elif event['type'] == 'log':
            self._log(event['text'], event.get('level', 'info'))
        elif event['type'] == 'done':
            self._show_done(event['result'])

    def _show_done(self, result: Result):
        self.working = False
        self.result = result
        if result.ok and self.updating:
            self.face.set_mood('happy')
            self.done_title.configure(text='WDO is updated')
            text = 'Starting WDO...'
            self.after(1200, self.finish)
        elif result.ok:
            self.face.set_mood('happy')
            self.done_title.configure(text='WDO is installed')
            where = 'the Start menu or the desktop shortcut' if self.plan.desktop else 'the Start menu'
            text = f'Press Start WDO, or open it later from {where}.'
            if result.notes:
                text += '\n\nNotes:\n- ' + '\n- '.join(result.notes)
        else:
            self.face.set_mood('sad')
            self.done_title.configure(text='The update could not finish' if self.updating else 'Setup could not finish')
            text = '\n'.join(result.errors)
            if self.updating:
                text += self._restart_old()
        self.done_text.configure(text=text)
        self.show('done')

    def _restart_old(self) -> str:
        """A failed update must not leave the person without WDO: start the version that is still there."""
        exe = self.plan.dir / 'WDO.exe'
        if exe.is_file():
            try:
                self.system.launch(exe)
                return '\n\nWDO was started again as it was before.'
            except Exception as exc:
                setup_log(f'[warn] could not restart WDO: {exc}')
        return ''

    def finish(self):
        """The Start WDO button: start the app, then close. (Close and the window's X just close.)"""
        if self.result and self.result.ok and self.result.exe:
            try:
                self.system.launch(self.result.exe)
            except Exception as exc:
                setup_log(f'[warn] could not start WDO: {exc}')
        self.destroy()

    def _selftest_steps(self):
        return [lambda: self.show('options'), lambda: self.show('install'), lambda: self.face.set_mood('busy'),
                lambda: self.show('done'), lambda: self.face.set_mood('happy'), lambda: self.show('welcome')]


class UninstallWindow(SetupWindow):
    """Confirm > removing > finished."""

    def __init__(self, install_dir, system, opts, selftest=None):
        super().__init__('Remove WDO from this computer')
        self.install_dir, self.system, self.opts = Path(install_dir), system, opts
        self.working = False
        self.result = None
        confirm = self._page('confirm')
        self._text(confirm, 'Remove WDO?', 0, size=16, bold=True)
        self._text(confirm, f'WDO will be removed from {self.install_dir}. The files you downloaded are not touched.', 1)
        self.purge_box = ctk.CTkCheckBox(confirm, text='Also delete my settings and downloaded tools',
                                         font=_mono(13, False), text_color=INK, fg_color=RED, hover_color='#E8283F',
                                         border_color=INK)
        self.purge_box.grid(row=2, column=0, sticky='w', pady=(4, 0))
        if opts.get('purge'):
            self.purge_box.select()
        self.bar, self.status, self.logbox = self._progress_widgets(self._page('work'))
        done = self._page('done')
        self.done_title = self._text(done, '', 0, size=16, bold=True)
        self.done_text = self._text(done, '', 1)
        self.btn_back.grid_remove()
        self._fit_window()
        self.protocol('WM_DELETE_WINDOW', self.on_cancel)
        self.show('confirm')
        if selftest is not None:
            self.after(600, self._selftest_step, 0)

    def _sync(self):
        page = self.current
        self.btn_next.configure(text={'confirm': 'Uninstall', 'work': 'Uninstall', 'done': 'Close'}.get(page, 'Next'),
                                state='disabled' if page == 'work' else 'normal')
        self.btn_cancel.configure(state='normal' if page == 'confirm' else 'disabled')

    def on_back(self):
        pass

    def on_cancel(self):
        if not self.working:
            self.destroy()

    def on_next(self):
        if self.current == 'confirm':
            self.working = True
            self.face.set_mood('busy')
            self.show('work')
            threading.Thread(target=self._work, args=(bool(self.purge_box.get()),), daemon=True).start()
        elif self.current == 'done':
            self.destroy()

    def _work(self, purge: bool):
        result = uninstall(self.install_dir, self.system, self.events.put, remove_data=purge,
                           register=self.opts.get('register', True))
        self.events.put({'type': 'done', 'result': result})

    def on_event(self, event: dict):
        if event['type'] == 'progress':
            self.bar.set(event['fraction'])
            if event.get('text'):
                self.status.configure(text=event['text'][:70])
        elif event['type'] == 'log':
            self._log(event['text'], event.get('level', 'info'))
        elif event['type'] == 'done':
            self.working = False
            self.result = event['result']
            ok = self.result.ok
            self.face.set_mood('happy' if ok else 'sad')
            self.done_title.configure(text='WDO was removed' if ok else 'Could not remove everything')
            lines = self.result.errors + self.result.notes
            self.done_text.configure(text='\n'.join(lines) if lines else 'Thank you for trying it.')
            self.show('done')

    def _selftest_steps(self):
        return [lambda: self.show('work'), lambda: self.show('done'), lambda: self.show('confirm')]


# --------------------------------------------------------------------------- #
# Entry points
# --------------------------------------------------------------------------- #
def run_gui(opts: dict, system, self_exe=None) -> int:
    payload = find_payload(opts.get('payload') or payload_dir())
    Wizard(system, payload, self_exe or sys.executable, existing=system.existing_install(), opts=opts).mainloop()
    return 0


def run_uninstall_gui(install_dir: Path, system, opts: dict) -> Optional[Result]:
    window = UninstallWindow(install_dir, system, opts)
    window.mainloop()
    return window.result


def run_selftest(path: str, system) -> int:
    """Open both windows, visit every page, and write OK / OK-PLAIN / FAIL to the result file."""
    payload = find_payload(payload_dir())
    problems, plain = [], False
    if getattr(sys, 'frozen', False) and payload is None:
        problems.append('The program (payload) is missing from this setup file.')
    for make in (lambda: Wizard(system, payload, sys.executable, selftest=path),
                 lambda: UninstallWindow(Path(tempfile.gettempdir()) / 'WDO', system, {}, selftest=path)):
        window = make()
        window.mainloop()
        problems += window.errors
        plain = plain or not window.face._mf_imgs
    if path:
        text = ('FAIL\n' + '\n'.join(problems)) if problems else ('OK-PLAIN\nPictures could not be loaded.' if plain else 'OK')
        Path(path).write_text(text, encoding='utf-8')
    return 1 if problems else 0


def main(argv=None, system=None) -> int:
    argv = list(sys.argv if argv is None else argv)
    opts = parse_args(argv)
    system = system or WindowsSystem()
    try:
        if opts['selftest'] is not None:                       # the build's test run must never touch real settings
            os.environ['WDO_DATA_DIR'] = tempfile.mkdtemp(prefix='wdo_selftest_')
        elif not opts['silent'] and not opts['stage2'] and not opts['update'] and already_running('Local\\WDO-setup-instance', 'WDO Setup'):
            close_splash()
            return 0
        if sys.platform.startswith('win'):
            try:
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('wdo.setup')
            except Exception:
                pass
        if opts['selftest'] is not None:
            return run_selftest(opts['selftest'], system)
        if opts['uninstall']:
            return run_uninstall(opts, system)
        if opts['silent']:
            return run_silent_install(opts, system)
        return run_gui(opts, system)
    except SystemExit:
        raise
    except Exception:
        report_crash(traceback.format_exc())
        return 1


if __name__ == '__main__':
    sys.exit(main())
