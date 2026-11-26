"""WDO updates itself from GitHub releases.

It stays switched off until it knows where your releases live: the name build.py --repo bakes into the program (the
GitHub workflow does this for you), or REPO below. Then, at start-up (and from Options > Check for
updates), it asks GitHub which release is the latest. When that is newer than this version, it downloads
WDO-Setup.exe from that release, checks it, and starts it with --update: Setup closes WDO, replaces the files and
starts the new WDO. No GitHub account, token or API key is needed.

Only the copy that Setup installed updates itself. The portable exe and a run from source never do.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import core

REPO = ''                          # 'owner/name' of the GitHub repository that holds the releases. Optional: build.py --repo does it
REPO_FILE = 'update_repo.txt'      # build.py --repo puts the repository name in this small file inside the program
MAX_TRIES = 2                      # automatic offers stop after this many accepted attempts at one release (see check)
ASSET = 'WDO-Setup.exe'            # the file attached to each release. It must have exactly this name.
WEB = 'https://github.com'
API = 'https://api.github.com'
CHECK_EVERY = 20 * 3600            # automatic checks at start-up: at most one in 20 hours
MIN_SIZE = 3_000_000               # a real Setup is tens of megabytes; anything this small is not one
DETACHED = (0x00000008 | 0x00000200) if core.IS_WIN else 0     # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP


class UpdateError(Exception):
    """A problem with a message the person can read."""


@dataclass
class Update:
    version: str                   # '1.2.0'
    tag: str                       # 'v1.2.0'
    url: str
    size: int = 0                  # bytes, when GitHub says
    sha256: str = ''               # lowercase hex, when GitHub says
    notes: str = ''                # the release description


@dataclass
class Check:
    status: str                    # off | throttled | current | available | error
    update: Optional[Update] = None
    message: str = ''


# --------------------------------------------------------------------------- #
# Is it on, and is this copy allowed to update itself?
# --------------------------------------------------------------------------- #
def baked_repo() -> str:
    """The repository name build.py put inside this program, or '' (a run from source, an older build)."""
    base = Path(getattr(sys, '_MEIPASS', '') or Path(__file__).resolve().parent)
    try:
        text = (base / REPO_FILE).read_text(encoding='utf-8').strip()
    except (OSError, ValueError):                                # missing, or not text at all
        return ''
    return text if re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', text) else ''


def repo() -> str:
    """Where releases live: an environment variable (for testing) wins, then the name built in, then REPO."""
    for name in (os.environ.get('WDO_UPDATE_REPO'), baked_repo(), REPO):
        name = (name or '').strip()
        if re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', name):
            return name
    return ''


def installed_copy() -> bool:
    """True for the copy Setup installed: it has uninstall.exe beside it."""
    if os.environ.get('WDO_UPDATE_ANYWHERE'):                    # tests and development only
        return True
    return bool(getattr(sys, 'frozen', False)) and (Path(sys.executable).parent / 'uninstall.exe').is_file()


def enabled() -> bool:
    return bool(repo()) and installed_copy()


# --------------------------------------------------------------------------- #
# Versions
# --------------------------------------------------------------------------- #
def parse_version(text) -> Optional[tuple]:
    """'v1.2.0' -> (1, 2, 0). Anything else (a beta tag, a name) is not a release we offer."""
    match = re.fullmatch(r'\s*v?(\d+(?:\.\d+){0,3})\s*', str(text or ''), re.IGNORECASE)
    return tuple(int(part) for part in match.group(1).split('.')) if match else None


def is_newer(tag, current) -> bool:
    new, old = parse_version(tag), parse_version(current)
    if new is None or old is None:
        return False
    size = max(len(new), len(old))
    return new + (0,) * (size - len(new)) > old + (0,) * (size - len(old))


# --------------------------------------------------------------------------- #
# Asking GitHub
# --------------------------------------------------------------------------- #
def _why(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f'GitHub answered with error {exc.code}'
    if isinstance(exc, urllib.error.URLError):
        return 'no connection to GitHub'
    return str(exc)[:120] or exc.__class__.__name__


def _latest_tag(name: str) -> Optional[str]:
    """The newest release's tag, read from where /releases/latest redirects to. None when there is no release yet.
    A wrong or private repository answers 404: that is raised, so the Options button can say something is off."""
    with urllib.request.urlopen(core._request(f'{WEB}/{name}/releases/latest', 'HEAD'), timeout=15) as resp:
        path = urllib.parse.urlparse(resp.geturl()).path
    marker = '/releases/tag/'
    if marker not in path:
        return None                                              # a repository with no releases lands on the list page
    return urllib.parse.unquote(path.split(marker, 1)[1]).strip('/')


def _describe(name: str, tag: str) -> Optional[Update]:
    """Turn a tag into an Update. The API adds notes, size and checksum; whatever goes wrong there, the update still works."""
    version = '.'.join(str(part) for part in parse_version(tag))
    update = Update(version, tag, f'{WEB}/{name}/releases/download/{urllib.parse.quote(tag)}/{ASSET}')
    try:
        request = core._request(f'{API}/repos/{name}/releases/tags/{urllib.parse.quote(tag)}')
        request.add_header('Accept', 'application/vnd.github+json')
        with urllib.request.urlopen(request, timeout=15) as resp:
            data = json.loads(resp.read().decode('utf-8', 'replace'))
        if not isinstance(data, dict):
            return update
        update.notes = str(data.get('body') or '').strip()
        assets = data.get('assets')
        if isinstance(assets, list):                             # a real release always lists its files, so this is the truth
            asset = next((a for a in assets if isinstance(a, dict) and a.get('name') == ASSET), None)
            if asset is None:
                return None                                      # the release exists but Setup is not attached (yet)
            size = asset.get('size')
            update.size = size if isinstance(size, int) and size > 0 else 0
            digest = str(asset.get('digest') or '')
            if re.fullmatch(r'sha256:[0-9a-fA-F]{64}', digest):
                update.sha256 = digest[7:].lower()
    except Exception:
        pass
    return update


def check(force: bool = False) -> Check:
    """Is there a newer release? Never raises. `force` skips the once-in-20-hours limit (the Options button)."""
    name = repo()
    if not name or not installed_copy():
        return Check('off')
    cleanup()
    state = core._load_state()
    now = time.time()
    if not force and now - float(state.get('app_update_checked', 0) or 0) < CHECK_EVERY:
        return Check('throttled')
    try:
        tag = _latest_tag(name)
    except Exception as exc:                                     # offline: say nothing, try again next start
        return Check('error', message=_why(exc))
    state = core._load_state()
    state['app_update_checked'] = now
    core._save_state(state)
    if not tag or not is_newer(tag, core.APP_VERSION):
        return Check('current')
    tries = state.get('app_update_tries')
    if not force and isinstance(tries, dict) and int(tries.get(tag, 0) or 0) >= MAX_TRIES:
        # It was downloaded and started twice, yet this program is still older than the release: the release is
        # labelled with a newer version than the program inside it. Stop asking by itself; the button still works.
        return Check('current', message=f'{tag} was already installed twice but this version still says {core.APP_VERSION}, '
                                         'so the release is probably labelled wrongly. Not asking again by itself.')
    update = _describe(name, tag)
    if update is None:                                           # a release just published, its Setup still being attached:
        state = core._load_state()                               # look again in an hour, not in twenty
        state['app_update_checked'] = now - CHECK_EVERY + 3600
        core._save_state(state)
        return Check('current', message='The newest release has no installer yet.')
    return Check('available', update)


# --------------------------------------------------------------------------- #
# Downloading and starting the update
# --------------------------------------------------------------------------- #
def updates_dir() -> Path:
    folder = core.data_dir() / 'updates'
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def cleanup(max_age: float = 3600) -> None:
    """Delete finished or half-finished downloads from earlier updates. A Setup that is still running is left alone."""
    try:
        for item in updates_dir().iterdir():
            try:
                if item.is_file() and time.time() - item.stat().st_mtime > max_age:
                    item.unlink()
            except OSError:
                pass
    except OSError:
        pass


def verify(path: Path, update: Update) -> None:
    """Raise UpdateError unless the file is the Setup GitHub described."""
    size = path.stat().st_size
    if size < MIN_SIZE:
        raise UpdateError('The downloaded file is too small to be WDO Setup.')
    if update.size and size != update.size:
        raise UpdateError('The downloaded file is the wrong size.')
    with open(path, 'rb') as handle:
        if handle.read(2) != b'MZ':
            raise UpdateError('The downloaded file is not a Windows program.')
    if update.sha256:
        digest = hashlib.sha256()
        with open(path, 'rb') as handle:
            for block in iter(lambda: handle.read(1 << 20), b''):
                digest.update(block)
        if digest.hexdigest() != update.sha256:
            raise UpdateError('The downloaded file does not match the checksum GitHub published.')


def download(update: Update, progress: Optional[Callable] = None, cancel=None) -> Path:
    """Download Setup for `update` and check it. Raises core.Cancelled or UpdateError."""
    cleanup()
    dest = updates_dir() / f'WDO-Setup-{update.version}.exe'
    try:
        core.download_file(update.url, dest, progress, cancel)
    except core.Cancelled:
        raise
    except Exception as exc:
        raise UpdateError(f'The download failed ({_why(exc)}).') from exc
    try:
        verify(dest, update)
    except UpdateError:
        dest.unlink(missing_ok=True)
        raise
    except OSError as exc:
        dest.unlink(missing_ok=True)
        raise UpdateError(f'The downloaded file could not be read ({exc}).') from exc
    try:                                                         # count the attempt (only the newest release is remembered)
        state = core._load_state()
        tries = state.get('app_update_tries') if isinstance(state.get('app_update_tries'), dict) else {}
        state['app_update_tries'] = {update.tag: int(tries.get(update.tag, 0) or 0) + 1}
        core._save_state(state)
    except Exception:
        pass
    return dest


def fresh_start_env() -> dict:
    """The environment for starting another program from this one. A one-file PyInstaller program leaves notes about
    its temporary folder in environment variables, and a program started with those notes can try to use that folder,
    which disappears as soon as this program closes. So the notes are left out (of the copy, never of our own)."""
    env = {key: value for key, value in os.environ.items() if key != '_MEIPASS2' and not key.startswith('_PYI_')}
    env['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
    return env


def apply(setup: Path, install_dir: Optional[Path] = None) -> bool:
    """Start the new Setup in update mode. The caller must close WDO straight afterwards."""
    folder = Path(install_dir) if install_dir else Path(sys.executable).parent
    try:
        subprocess.Popen([str(setup), '--update', '--dir', str(folder)], cwd=str(Path(setup).parent), creationflags=DETACHED,
                         close_fds=True, env=fresh_start_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception:
        return False
