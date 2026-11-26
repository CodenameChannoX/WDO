"""
WDO engine (no GUI code in here).

* Keeps its own copies of yt-dlp, Deno and ffmpeg in the user's data folder:
  downloads what is missing and updates what is old.
* Runs the official yt-dlp and retries failed downloads with different YouTube
  client settings; if YouTube's JavaScript challenge breaks it updates itself.
* Spotify links are never downloaded from Spotify. Title, artist and length are
  read from Spotify's public embed page, then the best match is found on
  YouTube and downloaded from there.
"""
from __future__ import annotations

import html
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import parse_qs, urlparse

APP_NAME = 'WDO'
APP_VERSION = '1.2.0'
IS_WIN = os.name == 'nt'
EXE = '.exe' if IS_WIN else ''
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
STALL_SECONDS = 150          # kill yt-dlp if it prints nothing for this long
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/126.0 Safari/537.36')

AUDIO_FORMATS = ['mp3', 'm4a', 'opus', 'flac', 'wav']
VIDEO_FORMATS = ['mp4', 'mkv']
AUDIO_QUALITIES = ['128', '192', '256', '320']                       # kbps
VIDEO_QUALITIES = ['360p', '480p', '720p', '1080p', '1440p', '2160p', 'Best']

DEFAULTS = {
    'folder': str(Path.home() / 'Downloads'),
    'mode': 'audio',               # audio | video
    'audio_format': 'mp3',
    'audio_quality': '192',
    'video_format': 'mp4',
    'video_quality': '1080p',
    'naming': 'title',             # title | channel
    'cover_art': True,
    'playlist': False,             # expand a video link that sits inside a playlist
    'attempts': 5,
    'speed_limit': 'none',         # none | 5M | 2M | 1M | 500K
    'cookies': 'none',             # none | firefox | chrome | edge | brave
    'channel': 'stable',           # yt-dlp update channel: stable | nightly
    'auto_update': True,
    'sound': True,
    'open_when_done': False,
}


class Cancelled(Exception):
    pass


class LinkError(Exception):
    """A link we can't handle; the message is shown to the user as-is."""


class SpotifyError(LinkError):
    pass


# --------------------------------------------------------------------------- #
# Folders, settings, logging
# --------------------------------------------------------------------------- #
def data_dir() -> Path:
    override = os.environ.get('WDO_DATA_DIR')
    if override:
        base = Path(override)
    elif IS_WIN:
        base = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local') / 'WDO'
    else:
        base = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local' / 'share') / 'wdo'
    base.mkdir(parents=True, exist_ok=True)
    return base


def load_settings() -> dict:
    settings = dict(DEFAULTS)
    try:
        saved = json.loads((data_dir() / 'settings.json').read_text(encoding='utf-8'))
        for key, value in saved.items():
            if key in DEFAULTS and type(value) is type(DEFAULTS[key]):
                settings[key] = value
    except Exception:
        pass
    return settings


def save_settings(settings: dict) -> None:
    try:
        (data_dir() / 'settings.json').write_text(json.dumps(settings, indent=2), encoding='utf-8')
    except OSError:
        pass


def _load_state() -> dict:
    try:
        return json.loads((data_dir() / 'state.json').read_text(encoding='utf-8'))
    except Exception:
        return {}


def _save_state(state: dict) -> None:
    try:
        (data_dir() / 'state.json').write_text(json.dumps(state), encoding='utf-8')
    except OSError:
        pass


_LOG_PATH: Optional[Path] = None


def start_session_log() -> None:
    global _LOG_PATH
    try:
        folder = data_dir() / 'logs'
        folder.mkdir(exist_ok=True)
        _LOG_PATH = folder / 'last-session.log'
        _LOG_PATH.write_text(f'{APP_NAME} session started {time.ctime()}\n', encoding='utf-8')
    except OSError:
        _LOG_PATH = None


def file_log(text: str) -> None:
    if _LOG_PATH is not None:
        try:
            with open(_LOG_PATH, 'a', encoding='utf-8') as handle:
                handle.write(f'{time.strftime("%H:%M:%S")} {text}\n')
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# Small helpers: processes and HTTP
# --------------------------------------------------------------------------- #
def child_env(*extra_dirs) -> dict:
    env = os.environ.copy()
    env.update({'PYTHONIOENCODING': 'utf-8', 'PYTHONUTF8': '1', 'NO_COLOR': '1'})
    dirs = [str(d) for d in extra_dirs if d]
    if dirs:
        env['PATH'] = os.pathsep.join(dirs + [env.get('PATH', '')])
    return env


def run_capture(cmd, timeout: float = 60, env: Optional[dict] = None, cancel=None) -> tuple[int, str, str]:
    """Run a command and return (exit code, stdout, stderr). Stops early if `cancel` is set."""
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                text=True, encoding='utf-8', errors='replace', creationflags=NO_WINDOW,
                                env=env or child_env(), start_new_session=not IS_WIN)
    except Exception as exc:
        return -1, '', str(exc)
    deadline = time.time() + timeout
    while True:
        try:
            out, err = proc.communicate(timeout=0.3)
            return proc.returncode, out or '', err or ''
        except subprocess.TimeoutExpired:
            if cancel is not None and cancel.is_set():
                kill_tree(proc)
                proc.communicate()
                raise Cancelled()
            if time.time() > deadline:
                kill_tree(proc)
                proc.communicate()
                return -2, '', 'timed out'


def kill_tree(proc: Optional[subprocess.Popen]) -> None:
    """Stop a process and everything it started (ffmpeg, Deno...)."""
    if proc is None or proc.poll() is not None:
        return
    try:
        if IS_WIN:
            subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], capture_output=True,
                           creationflags=NO_WINDOW, timeout=15)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _request(url: str, method: str = 'GET') -> urllib.request.Request:
    return urllib.request.Request(url, method=method, headers={'User-Agent': UA})


def download_file(url: str, dest: Path, progress: Optional[Callable] = None, cancel=None,
                  timeout: float = 30, tries: int = 2) -> None:
    """Download to dest.part and move into place only when complete."""
    tmp = dest.with_name(dest.name + '.part')
    last: Optional[Exception] = None
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(_request(url), timeout=timeout) as resp, open(tmp, 'wb') as out:
                total = int(resp.headers.get('Content-Length') or 0)
                done, ticked = 0, 0.0
                while True:
                    if cancel is not None and cancel.is_set():
                        raise Cancelled()
                    chunk = resp.read(1 << 18)
                    if not chunk:
                        break
                    out.write(chunk)
                    done += len(chunk)
                    if progress and time.time() - ticked > 0.15:
                        progress(done, total)
                        ticked = time.time()
            if total and done < total:
                raise OSError(f'download cut short ({done} of {total} bytes)')
            if progress:
                progress(done, total)
            os.replace(tmp, dest)
            return
        except Cancelled:
            tmp.unlink(missing_ok=True)
            raise
        except Exception as exc:
            last = exc
            if attempt + 1 < tries:
                time.sleep(2)
    tmp.unlink(missing_ok=True)
    raise OSError(str(last))


def latest_tag(repo: str) -> Optional[str]:
    """Latest GitHub release tag, read from the /releases/latest redirect (no API key, no rate limit)."""
    try:
        with urllib.request.urlopen(_request(f'https://github.com/{repo}/releases/latest', 'HEAD'), timeout=20) as r:
            tag = r.geturl().rstrip('/').rsplit('/', 1)[-1]
            return tag if tag and tag != 'latest' else None
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# Tool manager: yt-dlp, Deno, ffmpeg
# --------------------------------------------------------------------------- #
YTDLP_URL = {
    'stable': 'https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe',
    'nightly': 'https://github.com/yt-dlp/yt-dlp-nightly-builds/releases/latest/download/yt-dlp.exe',
}
YTDLP_REPO = {'stable': 'yt-dlp/yt-dlp', 'nightly': 'yt-dlp/yt-dlp-nightly-builds'}
DENO_URL = 'https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip'
FFMPEG_URLS = [                                    # smaller "shared" builds first, static builds as backup
    'https://github.com/yt-dlp/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl-shared.zip',
    'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl-shared.zip',
    'https://github.com/yt-dlp/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip',
    'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip',
]
DAY = 86400


class Tools:
    """Finds, installs and updates the programs the engine shells out to."""

    def __init__(self, emit: Optional[Callable[[dict], None]] = None):
        self.emit = emit or (lambda event: None)
        self.dir = data_dir() / 'bin'
        self.dir.mkdir(parents=True, exist_ok=True)
        self.ytdlp = self.dir / f'yt-dlp{EXE}'
        self.deno = self.dir / f'deno{EXE}'
        self.ffmpeg_dir = self.dir / 'ffmpeg'
        self.ffmpeg = self.ffmpeg_dir / f'ffmpeg{EXE}'

    def env(self) -> dict:
        return child_env(self.dir, self.ffmpeg_dir)

    def _say(self, tool: str, text: str, fraction: Optional[float] = None, state: str = 'working') -> None:
        file_log(f'[setup] {tool}: {text}')
        self.emit({'type': 'setup', 'tool': tool, 'text': text, 'fraction': fraction, 'state': state})

    def _progress(self, tool: str, done: int, total: int) -> None:
        mb = 1048576
        text = f'Downloading {done / mb:.1f} of {total / mb:.1f} MB' if total else f'Downloading {done / mb:.1f} MB'
        self._say(tool, text, done / total if total else None)

    # ---- versions ------------------------------------------------------- #
    def _version(self, exe: Path, args: list, pattern: str) -> Optional[str]:
        if not exe.exists():
            return None
        code, out, err = run_capture([str(exe), *args], timeout=30, env=self.env())
        found = re.search(pattern, out + '\n' + err, re.M)
        return found.group(1) if code == 0 and found else None

    def ytdlp_version(self) -> Optional[str]:
        return self._version(self.ytdlp, ['--ignore-config', '--version'], r'^(\d{4}\.\d{2}\.\d{2}[\d.]*)\s*$')

    def deno_version(self) -> Optional[str]:
        return self._version(self.deno, ['--version'], r'^deno (\d+\.\d+\.\d+)')

    def ffmpeg_version(self) -> Optional[str]:
        return self._version(self.ffmpeg, ['-version'], r'^ffmpeg version (\S+)')

    # ---- installs ------------------------------------------------------- #
    def install_ytdlp(self, channel: str = 'stable', cancel=None) -> None:
        self._say('yt-dlp', 'Downloading...', 0.0)
        download_file(YTDLP_URL[channel], self.ytdlp, lambda d, t: self._progress('yt-dlp', d, t), cancel)
        if not IS_WIN:
            self.ytdlp.chmod(0o755)
        if self.ytdlp_version() is None:
            self.ytdlp.unlink(missing_ok=True)
            raise RuntimeError('the downloaded yt-dlp would not start (antivirus?)')

    def install_deno(self, cancel=None) -> None:
        self._say('Deno', 'Downloading...', 0.0)
        archive = self.dir / 'deno.zip'
        download_file(DENO_URL, archive, lambda d, t: self._progress('Deno', d, t), cancel)
        try:
            with zipfile.ZipFile(archive) as bundle:
                member = next(n for n in bundle.namelist() if n.replace('\\', '/').rsplit('/', 1)[-1] == f'deno{EXE}')
                tmp = self.deno.with_name(self.deno.name + '.new')
                with bundle.open(member) as src, open(tmp, 'wb') as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
            if not IS_WIN:
                tmp.chmod(0o755)
            os.replace(tmp, self.deno)
        finally:
            archive.unlink(missing_ok=True)
        if self.deno_version() is None:
            self.deno.unlink(missing_ok=True)
            raise RuntimeError('the downloaded Deno would not start (antivirus?)')

    def install_ffmpeg(self, cancel=None) -> None:
        archive = self.dir / 'ffmpeg.zip'
        failure: Optional[Exception] = None
        for url in FFMPEG_URLS:
            try:
                self._say('ffmpeg', 'Downloading...', 0.0)
                download_file(url, archive, lambda d, t: self._progress('ffmpeg', d, t), cancel)
                failure = None
                break
            except Cancelled:
                raise
            except Exception as exc:
                failure = exc
        if failure is not None:
            raise RuntimeError(f'could not download ffmpeg ({failure})')
        staging = self.dir / 'ffmpeg_new'
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir()
        try:
            self._say('ffmpeg', 'Unpacking...', None)
            with zipfile.ZipFile(archive) as bundle:
                for info in bundle.infolist():
                    name = info.filename.replace('\\', '/')
                    base = name.rsplit('/', 1)[-1]
                    if info.is_dir() or '/bin/' not in name or base.lower().startswith('ffplay'):
                        continue
                    with bundle.open(info) as src, open(staging / base, 'wb') as dst:
                        shutil.copyfileobj(src, dst, 1 << 20)
                    if not IS_WIN:
                        (staging / base).chmod(0o755)
            code, out, err = run_capture([str(staging / f'ffmpeg{EXE}'), '-version'], timeout=30)
            if code != 0:
                raise RuntimeError('the downloaded ffmpeg would not start (antivirus?)')
            shutil.rmtree(self.ffmpeg_dir, ignore_errors=True)
            os.replace(staging, self.ffmpeg_dir)
        finally:
            archive.unlink(missing_ok=True)
            shutil.rmtree(staging, ignore_errors=True)

    # ---- updates -------------------------------------------------------- #
    def update_ytdlp(self, channel: str = 'stable', cancel=None,
                     timeout: float = 240) -> tuple[Optional[str], Optional[str], bool]:
        """Returns (old version, new version, whether the check itself worked)."""
        old = self.ytdlp_version()
        if old is None:
            return None, None, False
        current = 'nightly' if old.count('.') >= 3 else 'stable'
        args = ['-U'] if channel == current else ['--update-to', channel]
        code, out, err = run_capture([str(self.ytdlp), '--ignore-config', *args], timeout=timeout,
                                     env=self.env(), cancel=cancel)
        file_log(f'[update] yt-dlp {args}: code {code} {(out + err).strip()[:300]}')
        new = self.ytdlp_version()
        checked = code == 0 and new is not None
        if not checked:                      # the built-in updater failed: compare tags and re-download ourselves
            tag = latest_tag(YTDLP_REPO[channel])
            if tag is not None:
                checked = True
                if channel != current or tag != (new or old):
                    self.install_ytdlp(channel, cancel)
                    new = self.ytdlp_version()
        return old, new, checked

    def _ensure_ytdlp(self, settings: dict, cancel) -> None:
        channel = settings.get('channel', 'stable')
        version = self.ytdlp_version()
        if version is None:
            self.install_ytdlp(channel, cancel)
            self._say('yt-dlp', f'Installed {self.ytdlp_version()}', 1.0, 'ok')
            return
        if not settings.get('auto_update', True):
            self._say('yt-dlp', f'Version {version}', 1.0, 'ok')
            return
        self._say('yt-dlp', 'Checking for updates...', None)
        old, new, checked = self.update_ytdlp(channel, cancel, timeout=90)
        if not checked:
            self._say('yt-dlp', f"Couldn't check for updates (offline?). Using {new or old}", 1.0, 'ok')
        elif new and new != old:
            self._say('yt-dlp', f'Updated {old} to {new}', 1.0, 'ok')
        else:
            self._say('yt-dlp', f'Up to date ({new or old})', 1.0, 'ok')

    def _ensure_deno(self, settings: dict, cancel) -> None:
        version, state, now = self.deno_version(), _load_state(), time.time()
        if version is None:
            self.install_deno(cancel)
            state['deno_checked'] = now
            _save_state(state)
            self._say('Deno', f'Installed {self.deno_version()}', 1.0, 'ok')
            return
        if settings.get('auto_update', True) and now - state.get('deno_checked', 0) > 14 * DAY:
            self._say('Deno', 'Checking for updates...', None)
            tag = latest_tag('denoland/deno')
            if tag is not None:
                if tag.lstrip('v') != version:
                    self.install_deno(cancel)
                    version = self.deno_version() or version
                state['deno_checked'] = now
                _save_state(state)
        self._say('Deno', f'Version {version}', 1.0, 'ok')

    def _ensure_ffmpeg(self, settings: dict, cancel) -> None:
        version, state, now = self.ffmpeg_version(), _load_state(), time.time()
        stale = settings.get('auto_update', True) and now - state.get('ffmpeg_checked', now) > 120 * DAY
        if version is None or stale:
            self.install_ffmpeg(cancel)
            state['ffmpeg_checked'] = now
            _save_state(state)
            version = self.ffmpeg_version()
            self._say('ffmpeg', f'Installed {version}', 1.0, 'ok')
            return
        state.setdefault('ffmpeg_checked', now)
        _save_state(state)
        self._say('ffmpeg', f'Version {version}', 1.0, 'ok')

    def ensure(self, settings: dict, cancel=None) -> dict:
        """Install what is missing, update what is old. One tool failing never stops the others."""
        errors = {}
        for tool, step in (('yt-dlp', self._ensure_ytdlp), ('Deno', self._ensure_deno),
                           ('ffmpeg', self._ensure_ffmpeg)):
            try:
                step(settings, cancel)
            except Cancelled:
                raise
            except Exception as exc:
                errors[tool] = str(exc)
                self._say(tool, str(exc), None, 'error')
        versions = {'ytdlp': self.ytdlp_version(), 'deno': self.deno_version(), 'ffmpeg': self.ffmpeg_version()}
        return {'errors': errors, **versions, 'usable': bool(versions['ytdlp'])}

    def repair(self) -> None:
        """Forget everything we downloaded so the next ensure() fetches it all again."""
        for item in (self.ytdlp, self.deno):
            item.unlink(missing_ok=True)
        shutil.rmtree(self.ffmpeg_dir, ignore_errors=True)
        _save_state({})


# --------------------------------------------------------------------------- #
# Link classification
# --------------------------------------------------------------------------- #
def _host(url: str) -> str:
    text = url.strip()
    return urlparse(text if '//' in text else '//' + text).netloc.lower().split(':')[0]


def _is_host(host: str, *domains: str) -> bool:
    return any(host == d or host.endswith('.' + d) for d in domains)


def classify(url: str) -> str:
    """Return 'youtube', 'spotify' or 'unknown'."""
    if url.strip().lower().startswith('spotify:'):
        return 'spotify'
    host = _host(url)
    if _is_host(host, 'youtube.com', 'youtu.be', 'youtube-nocookie.com'):
        return 'youtube'
    if _is_host(host, 'spotify.com', 'spotify.link', 'spoti.fi'):
        return 'spotify'
    return 'unknown'


def _youtube_plan(url: str, include_playlist: bool) -> tuple[bool, bool]:
    """Return (use the playlist folder layout, yt-dlp --no-playlist) for a YouTube link."""
    parts = urlparse(url)
    if parts.path.startswith(('/playlist', '/browse')):
        return True, False
    list_id = (parse_qs(parts.query).get('list') or [''])[0]
    wants_list = include_playlist and bool(list_id) and not list_id.startswith('RD')   # RD = auto "radio" mixes
    return wants_list, not wants_list


def sanitize_filename(name: str, limit: int = 150) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name).strip(' .')
    return name[:limit].rstrip(' .') or '_'


def output_template(naming: str, playlist_layout: bool) -> str:
    name = '%(channel,uploader|Unknown)s - %(title)s' if naming == 'channel' else '%(title)s'
    if playlist_layout:
        return f'%(playlist_title|Playlist)s/%(playlist_index)02d - {name}.%(ext)s'
    return f'{name}.%(ext)s'


def video_selector(quality: str, container: str = 'mp4') -> str:
    found = re.match(r'\d+', quality)
    if not found:
        return 'bv*+ba/b'
    height = int(found.group())
    if container == 'mp4' and height <= 1080:     # H.264 + AAC plays on everything
        return (f'bv*[height<={height}][vcodec^=avc1]+ba[ext=m4a]/'
                f'bv*[height<={height}]+ba/b[height<={height}]/b')
    return f'bv*[height<={height}]+ba/b[height<={height}]/b'


# Cover art: convert to JPEG and crop the middle square (YouTube Music thumbnails are 16:9 with the cover centred).
SQUARE_COVER = ('ThumbnailsConvertor+FFmpeg_o:-c:v mjpeg '
                '-vf crop="\'if(gt(ih,iw),iw,ih)\':\'if(gt(iw,ih),ih,iw)\'"')


# --------------------------------------------------------------------------- #
# Spotify: read track metadata from the public embed page (no account, no API key)
# --------------------------------------------------------------------------- #
@dataclass
class Track:
    title: str
    artist: str
    duration: float = 0.0      # seconds, 0 = unknown
    album: str = ''
    cover: str = ''

    @property
    def label(self) -> str:
        return f'{self.artist} - {self.title}' if self.artist else self.title


_SPOTIFY_REF = re.compile(
    r'(?:open\.spotify\.com/(?:intl-[a-zA-Z-]+/)?(?:embed/)?|spotify:)'
    r'(track|album|playlist)[/:]([A-Za-z0-9]{10,})')
_NEXT_DATA = re.compile(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


def _get(url: str, timeout: int = 20) -> tuple[str, bytes]:
    request = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Language': 'en-US,en;q=0.9'})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.geturl(), response.read()


def _walk(node):
    """Yield every dict inside a JSON structure, in document order."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


def _artists(item: dict) -> str:
    artists = item.get('artists')
    if isinstance(artists, dict):                       # {"items": [{"profile": {"name": ...}}]}
        artists = artists.get('items')
    names = []
    if isinstance(artists, list):
        for artist in artists:
            if isinstance(artist, dict):
                name = artist.get('name') or (artist.get('profile') or {}).get('name')
                if name:
                    names.append(str(name))
    return ' '.join((', '.join(names) or str(item.get('subtitle') or '')).split())


def _duration(item: dict) -> float:
    value = item.get('duration', item.get('duration_ms'))
    if isinstance(value, dict):
        value = value.get('totalMilliseconds')
    try:
        seconds = float(value) / 1000.0                 # Spotify reports milliseconds
    except (TypeError, ValueError):
        return 0.0
    return seconds if seconds >= 5 else 0.0


def _cover(node) -> str:
    best, width = '', -1
    for item in _walk(node):
        url = item.get('url')
        if isinstance(url, str) and 'scdn.co/image' in url:
            w = item.get('width') or item.get('maxWidth') or 0
            if isinstance(w, (int, float)) and w >= width:
                best, width = url, w
    return best


def parse_embed(page: str, kind: str, spotify_id: str) -> tuple[str, list[Track]]:
    """Pull (collection name, tracks) out of a Spotify embed page."""
    match = _NEXT_DATA.search(page)
    if not match:
        raise SpotifyError('unrecognised page layout')
    data = json.loads(match.group(1))
    root = next((d for d in _walk(data) if d.get('uri') == f'spotify:{kind}:{spotify_id}'), data)
    name = str(root.get('name') or root.get('title') or '').strip() if isinstance(root, dict) else ''
    album_cover = _cover(root) if kind == 'album' else ''
    tracks, seen = [], set()
    for item in _walk(root):
        uri = item.get('uri')
        if not (isinstance(uri, str) and uri.startswith('spotify:track:')) or uri in seen:
            continue
        title = str(item.get('title') or item.get('name') or '').strip()
        if not title:
            continue
        seen.add(uri)
        album = item.get('albumOfTrack') or item.get('album')
        album_name = str(album.get('name') or '') if isinstance(album, dict) else ''
        tracks.append(Track(
            title=title,
            artist=_artists(item),
            duration=_duration(item),
            album=album_name or (name if kind == 'album' else ''),
            cover=_cover(item) or album_cover,
        ))
    return name, tracks


def _track_from_title(page: str) -> Optional[Track]:
    """Last resort for single tracks: '<Song> - song by <Artist> | Spotify'."""
    match = re.search(r'<title>\s*(.*?)\s*</title>', page, re.S)
    if not match:
        return None
    found = re.match(r'(.+?) - (?:song|single)(?: and lyrics)? by (.+?) \| Spotify', html.unescape(match.group(1)))
    return Track(title=found.group(1), artist=found.group(2)) if found else None


def resolve_spotify(url: str) -> tuple[str, str, list[Track]]:
    """Return (kind, collection name, tracks) for a Spotify track, album or playlist link."""
    ref = _SPOTIFY_REF.search(url)
    if not ref and _is_host(_host(url), 'spotify.link', 'spoti.fi'):
        try:
            ref = _SPOTIFY_REF.search(_get(url)[0])      # short link: follow the redirect
        except Exception as exc:
            raise SpotifyError(f"Couldn't open that Spotify short link ({exc}).") from exc
    if not ref:
        raise SpotifyError('Only Spotify track, album and playlist links are supported.')
    kind, spotify_id = ref.groups()

    reason = ''
    try:
        page = _get(f'https://open.spotify.com/embed/{kind}/{spotify_id}')[1].decode('utf-8', 'replace')
        name, tracks = parse_embed(page, kind, spotify_id)
        if tracks:
            return kind, name, tracks
        reason = 'no tracks found on the page'
    except Exception as exc:                             # network error, layout change, bad JSON
        reason = str(exc)
    if kind == 'track':
        try:
            page = _get(f'https://open.spotify.com/track/{spotify_id}')[1].decode('utf-8', 'replace')
            track = _track_from_title(page)
            if track:
                return kind, track.title, [track]
        except Exception as exc:
            reason = str(exc)
    raise SpotifyError(f"Couldn't read that Spotify link ({reason}). It may be private, "
                       'or Spotify changed its page layout.')


# --------------------------------------------------------------------------- #
# Matching a Spotify track to a YouTube video
# --------------------------------------------------------------------------- #
_BAD_WORDS = ('live', 'cover', 'remix', 'karaoke', 'instrumental', 'tribute', 'slowed', 'sped up',
              'reverb', '8d', 'nightcore', 'reaction', 'tutorial', 'mashup', 'acoustic', 'loop')
_WRONG_VERSION = ('cover', 'karaoke', 'tribute', 'instrumental')   # same length, wrong recording
GOOD_ENOUGH = 55     # stop searching once a candidate scores this well
MIN_SCORE = -15      # below this we report "no match" instead of guessing


def _norm(text: str) -> str:
    return re.sub(r'\W+', ' ', text.lower()).strip()


def score_candidate(entry: dict, track: Track) -> float:
    title = _norm(entry.get('title') or '')
    channel = _norm(entry.get('channel') or entry.get('uploader') or '')
    wanted = _norm(track.title)
    artist = _norm(track.artist.split(',')[0])
    score = 0.0
    duration = entry.get('duration')
    if track.duration and duration:
        diff = abs(float(duration) - track.duration)
        score += 40 if diff <= 2 else 25 if diff <= 5 else 5 if diff <= 10 else -min(diff, 90)
    if wanted and wanted in title:
        score += 15
    if artist:
        squashed = artist.replace(' ', '')
        if artist in title or squashed in channel.replace(' ', '') or squashed in title.replace(' ', ''):
            score += 10
        else:
            score -= 15                                 # nobody mentions the artist: probably someone else's upload
    if channel.endswith(' topic'):                      # YouTube's auto-generated "Artist - Topic" uploads
        score += 20
    for word in _BAD_WORDS:
        pattern = rf'\b{re.escape(word)}\b'
        if re.search(pattern, title) and not re.search(pattern, wanted):
            score -= 50 if word in _WRONG_VERSION else 30
    return score


# --------------------------------------------------------------------------- #
# Errors: what to say, and whether trying again can help
# --------------------------------------------------------------------------- #
_HINTS = [
    (('sign in to confirm you', 'not a bot'),
     "YouTube wants proof you're not a bot. Pick your browser under Options > Cookies from."),
    (('confirm your age', 'age-restricted', 'age restricted'),
     'Age-restricted video. Pick a browser where you are signed in under Options > Cookies from.'),
    (('private video',), 'This video is private.'),
    (('members-only', 'members only', 'join this channel'), 'Members-only video.'),
    (('copyright',), 'Blocked on copyright grounds.'),
    (('video unavailable', 'is not available', 'has been removed', 'no longer available'),
     'Video unavailable (removed, private or blocked in your country).'),
    (('http error 403',), 'YouTube refused the download (HTTP 403).'),
    (('http error 429', 'too many requests'), 'YouTube is rate-limiting this connection (HTTP 429).'),
    (('requested format is not available',), 'YouTube did not offer that quality.'),
    (('getaddrinfo', 'urlopen error', 'timed out', 'connection reset', 'network is unreachable'),
     'Network problem. Check your internet connection.'),
    (('no space left',), 'The disk is full.'),
    (('permission denied',), "Can't write to that folder."),
]
_PERMANENT = ('private video', 'members-only', 'members only', 'join this channel', 'copyright',
              'has been removed', 'account associated', 'terminated', 'unsupported url', 'is not a valid url',
              'premieres in', 'live event will begin', 'no space left', 'permission denied')
_SOFT = ('video unavailable', 'not available', 'age-restricted', 'age restricted', 'confirm your age',
         'inappropriate')


def friendly(message: str) -> str:
    text = re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', message).strip()
    text = re.sub(r'^ERROR:\s*', '', text)
    lowered = text.lower()
    for needles, hint in _HINTS:
        if any(n in lowered for n in needles):
            return hint
    return text[:300]


def classify_errors(errors: list[str]) -> str:
    """'permanent' = never retry, 'soft' = try once more, 'retry' = keep trying."""
    kinds = []
    for error in errors or ['']:
        low = error.lower()
        if 'requested format' in low:
            kinds.append('retry')
        elif any(p in low for p in _PERMANENT):
            kinds.append('permanent')
        elif any(p in low for p in _SOFT):
            kinds.append('soft')
        else:
            kinds.append('retry')
    if all(k == 'permanent' for k in kinds):
        return 'permanent'
    return 'retry' if 'retry' in kinds else 'soft'


# Each retry changes how yt-dlp talks to YouTube. YouTube currently returns intermittent 403s that clear
# on a retry, and different player clients fail independently, so we rotate through them.
PROFILES = [
    ('standard settings', []),
    ('the web embedded client', ['--extractor-args', 'youtube:player_client=default,web_embedded']),
    ('the TV client over IPv4', ['--extractor-args', 'youtube:player_client=default,tv_downgraded',
                                 '--force-ipv4']),
    ('slow and gentle mode', ['--extractor-args', 'youtube:player_client=tv_downgraded,web_embedded,visionos',
                              '--force-ipv4', '--sleep-requests', '1.5']),
]


# --------------------------------------------------------------------------- #
# The engine
# --------------------------------------------------------------------------- #
@dataclass
class RunResult:
    code: int = 0
    files: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    js_broken: bool = False
    stalled: bool = False


def _num(text: str) -> Optional[float]:
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _short(text: str, limit: int = 60) -> str:
    return text if len(text) <= limit else text[:limit - 1] + '…'


def _fmt_time(seconds) -> str:
    minutes, secs = divmod(int(seconds or 0), 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours}:{minutes:02d}:{secs:02d}' if hours else f'{minutes}:{secs:02d}'


_PP_TEXT = {'ExtractAudio': 'Converting', 'Merger': 'Merging video and audio',
            'EmbedThumbnail': 'Adding cover art', 'Metadata': 'Writing tags', 'FFmpegMetadata': 'Writing tags'}
_JS_BROKEN = ('solving failed', 'javascript runtime', 'js runtime', 'challenge solver')


class Engine:
    """Runs a batch of links. `emit` receives dict events and must be thread-safe."""

    def __init__(self, settings: dict, tools: Tools, emit: Callable[[dict], None], cancel: threading.Event):
        self.s = {**DEFAULTS, **settings}
        self.tools = tools
        self.emit = emit
        self.cancel = cancel
        self.ok = 0
        self.failed = 0
        self.files: list[str] = []
        self.link_index = 0
        self.link_total = 1
        self.item_index = 1
        self.item_total = 1
        self.label: Optional[str] = None          # shown instead of the YouTube title (Spotify items)
        self.title = ''
        self.proc: Optional[subprocess.Popen] = None
        self.channel_changed: Optional[str] = None
        self._cookies_off = False
        self._heal_steps = ['update'] + (['nightly'] if self.s['channel'] == 'stable' else []) + ['deno']

    # ---- events -------------------------------------------------------- #
    def log(self, text: str, level: str = 'info') -> None:
        file_log(f'[{level}] {text}')
        self.emit({'type': 'log', 'text': text, 'level': level})

    def _report(self, fraction: float, text: str) -> None:
        fraction = max(0.0, min(fraction, 1.0))
        within_link = (self.item_index - 1 + fraction) / max(self.item_total, 1)
        overall = (self.link_index + within_link) / max(self.link_total, 1)
        self.emit({'type': 'progress', 'item': fraction, 'overall': min(overall, 1.0), 'text': text})

    def _sleep(self, seconds: float) -> None:
        end = time.time() + seconds
        while time.time() < end:
            if self.cancel.is_set():
                raise Cancelled()
            time.sleep(0.2)

    def kill(self) -> None:
        kill_tree(self.proc)

    # ---- one yt-dlp run ------------------------------------------------ #
    def _command(self, url: str, outdir: Path, template: str, mode: str, noplaylist: bool,
                 extra: list, lite: bool, archive: Path) -> list:
        s, t = self.s, self.tools
        cmd = [str(t.ytdlp), '--ignore-config', '--newline', '--progress', '--no-mtime',
               '--retries', '10', '--fragment-retries', '10', '--extractor-retries', '3',
               '--socket-timeout', '30', '--concurrent-fragments', '4',
               '--progress-template',
               'download:MDP|%(progress.status)s|%(progress.downloaded_bytes)s|%(progress.total_bytes)s'
               '|%(progress.total_bytes_estimate)s|%(progress.speed)s|%(progress.eta)s',
               '--progress-template', 'postprocess:MDPP|%(progress.status)s|%(progress.postprocessor)s',
               '--print', 'before_dl:MDT|%(playlist_index)s|%(n_entries)s|%(title)s',
               '--print', 'after_move:MDF|%(filepath)s',
               '--download-archive', str(archive),
               '--no-playlist' if noplaylist else '--yes-playlist',
               '-P', str(outdir), '-o', template]
        if t.deno.exists():
            cmd += ['--js-runtimes', f'deno:{t.deno}']
        if t.ffmpeg_dir.exists():
            cmd += ['--ffmpeg-location', str(t.ffmpeg_dir)]
        if mode == 'audio':
            fmt = s['audio_format']
            cmd += ['-f', 'bestaudio/best', '-x', '--audio-format', fmt]
            if fmt in ('mp3', 'm4a'):
                cmd += ['--audio-quality', f"{s['audio_quality']}K"]
            if s['cover_art'] and not lite:
                if fmt != 'wav':
                    cmd += ['--embed-metadata']
                if fmt in ('mp3', 'm4a', 'opus', 'flac'):
                    cmd += ['--embed-thumbnail', '--convert-thumbnails', 'jpg', '--ppa', SQUARE_COVER]
        else:
            cmd += ['-f', video_selector(s['video_quality'], s['video_format']),
                    '--merge-output-format', s['video_format'], '--embed-metadata']
        if s['speed_limit'] != 'none':
            cmd += ['--limit-rate', s['speed_limit']]
        if s['cookies'] != 'none' and not self._cookies_off:
            cmd += ['--cookies-from-browser', s['cookies']]
        return cmd + list(extra) + [url]

    def _run_once(self, cmd: list) -> RunResult:
        file_log('[run] ' + ' '.join(cmd))
        result = RunResult()
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                text=True, encoding='utf-8', errors='replace', bufsize=1,
                                env=self.tools.env(), creationflags=NO_WINDOW,
                                start_new_session=not IS_WIN)
        self.proc = proc
        last_output = [time.time()]
        stop = threading.Event()

        def watchdog():
            while not stop.wait(0.5):
                if self.cancel.is_set() or time.time() - last_output[0] > STALL_SECONDS:
                    result.stalled = not self.cancel.is_set()
                    kill_tree(proc)
                    return

        threading.Thread(target=watchdog, daemon=True).start()
        try:
            for raw in proc.stdout:
                last_output[0] = time.time()
                self._handle_line(re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', raw.rstrip('\r\n')), result)
        finally:
            stop.set()
            result.code = proc.wait()
            self.proc = None
        if self.cancel.is_set():
            raise Cancelled()
        if result.stalled:
            result.errors.append(f'Stalled: yt-dlp stopped responding for {STALL_SECONDS} seconds')
            result.code = result.code or 1
        return result

    def _handle_line(self, line: str, result: RunResult) -> None:
        index = line.find('MDP|')
        if index >= 0:
            status, done, total, estimate, speed, eta = (line[index + 4:].split('|') + [''] * 6)[:6]
            size = _num(total) or _num(estimate) or 0
            fraction = (_num(done) or 0) / size if size else 0.0
            text = f'{_short(self.label or self.title or "Downloading")}: {fraction * 100:.0f}%'
            if _num(speed):
                text += f' at {_num(speed) / 1048576:.1f} MB/s'
            if _num(eta) is not None:
                text += f', {_fmt_time(_num(eta))} left'
            self._report(fraction, text)
            return
        index = line.find('MDPP|')
        if index >= 0:
            status, _, name = line[index + 5:].partition('|')
            if status == 'started' and name in _PP_TEXT:
                self._report(1.0, f'{_PP_TEXT[name]}…')
            return
        index = line.find('MDT|')
        if index >= 0:
            number, count, title = (line[index + 4:].split('|', 2) + ['', '', ''])[:3]
            if number.isdigit() and count.isdigit():
                self.item_index, self.item_total = int(number), int(count)
            self.title = title
            self._report(0.0, f'{_short(self.label or title)}: starting')
            return
        index = line.find('MDF|')
        if index >= 0:
            path = line[index + 4:].strip()
            result.files.append(path)
            self.files.append(path)
            self.ok += 1
            self.log(f'Saved {Path(path).name}', 'ok')
            return
        if line.startswith('ERROR:'):
            result.errors.append(line[6:].strip())
        elif line.startswith('WARNING:'):
            text = line[8:].strip()
            if text not in result.warnings:
                result.warnings.append(text)
            if any(k in text.lower() for k in _JS_BROKEN):
                result.js_broken = True
        file_log(line)

    # ---- fail-safe ------------------------------------------------------ #
    def _heal(self) -> bool:
        """Fix YouTube's JavaScript challenge: newer yt-dlp, then the nightly build, then a fresh Deno."""
        if not self._heal_steps:
            return False
        step = self._heal_steps.pop(0)
        try:
            if step == 'update':
                self.log('YouTube changed something. Checking for a newer yt-dlp...', 'warn')
                old, new, checked = self.tools.update_ytdlp(self.s['channel'], self.cancel)
                return bool(checked and new != old)
            if step == 'nightly':
                self.log('Switching yt-dlp to the nightly build, where fixes land first...', 'warn')
                old, new, checked = self.tools.update_ytdlp('nightly', self.cancel)
                if checked:
                    self.s['channel'] = self.channel_changed = 'nightly'
                return bool(checked and new != old)
            self.log('Reinstalling Deno...', 'warn')
            self.tools.install_deno(self.cancel)
            return True
        except Cancelled:
            raise
        except Exception as exc:
            self.log(f'Could not fix it automatically: {exc}', 'warn')
            return False

    def _download(self, url: str, outdir: Path, template: str, mode: str, noplaylist: bool) -> list:
        attempts = max(1, min(int(self.s.get('attempts', 5)), 10))
        archive = Path(tempfile.gettempdir()) / f'wdo_archive_{os.getpid()}_{time.time_ns()}.txt'
        files: list = []
        lite = False
        last: Optional[RunResult] = None
        tried = 0
        try:
            for attempt in range(1, attempts + 1):
                if self.cancel.is_set():
                    raise Cancelled()
                tried = attempt
                label, extra = PROFILES[(attempt - 1) % len(PROFILES)]
                self.emit({'type': 'attempt', 'n': attempt, 'of': attempts})
                if attempt > 1:
                    self.log(f'Try {attempt} of {attempts}, using {label}')
                result = self._run_once(self._command(url, outdir, template, mode, noplaylist, extra, lite, archive))
                files += result.files
                last = result
                if result.js_broken:
                    self._heal()
                if result.code == 0:
                    if not files:
                        self.log('Nothing new to download. It may already be saved.')
                    return files
                kind = classify_errors(result.errors)
                final = attempt == attempts or kind == 'permanent' or (kind == 'soft' and attempt >= 2)
                for warning in result.warnings[:3]:
                    self.log(_short(friendly(warning), 240), 'warn')
                for error in dict.fromkeys(result.errors):
                    self.log(friendly(error), 'err' if final else 'warn')
                if final:
                    break
                text = ' '.join(result.errors).lower()
                if 'ffmpeg' in text and ('not found' in text or 'not installed' in text):
                    self.log('ffmpeg is missing. Reinstalling it...', 'warn')
                    self.tools.install_ffmpeg(self.cancel)
                if 'cookie' in text and self.s['cookies'] != 'none':
                    self._cookies_off = True
                    self.log("Couldn't read cookies from the browser. Continuing without them.", 'warn')
                if 'thumbnail' in text or 'postprocessing' in text:
                    lite = True
                    self.log('Cover art failed, so the next try skips it.', 'warn')
                if attempt < attempts:
                    wait = min(3 * attempt, 15)
                    self.log(f'Trying again in {wait} seconds...')
                    self._sleep(wait)
            self.failed += max(1, len(set(last.errors)) if last else 1)
            self.log(f'Gave up on this link after {tried} {"try" if tried == 1 else "tries"}.', 'err')
            if last and any('not a bot' in e.lower() for e in last.errors):
                self.log('Tip: Options > Cookies from > your browser (signed in to YouTube) fixes the bot check.', 'warn')
            return files
        finally:
            archive.unlink(missing_ok=True)

    # ---- batch ---------------------------------------------------------- #
    def run(self, urls: list[str]) -> None:
        if not self.tools.ytdlp.exists():
            raise RuntimeError('yt-dlp is not installed yet')
        if not self.tools.ffmpeg.exists():
            self.log('ffmpeg is missing, so converting and merging will fail. Use Options > Repair tools.', 'warn')
        self.link_total = len(urls)
        for index, url in enumerate(urls):
            self.link_index = index
            self.item_index = self.item_total = 1
            self.label = None
            self.title = ''
            if self.cancel.is_set():
                break
            try:
                kind = classify(url)
                if kind == 'youtube':
                    self._youtube(url)
                elif kind == 'spotify':
                    self._spotify(url)
                else:
                    self.failed += 1
                    self.log(f'Skipped, not a YouTube or Spotify link: {url}', 'err')
            except Cancelled:
                break
            except LinkError as exc:
                self.failed += 1
                self.log(str(exc), 'err')
            except Exception as exc:
                if self.cancel.is_set():
                    break
                self.failed += 1
                self.log(friendly(str(exc)), 'err')

    def _youtube(self, url: str) -> None:
        if re.match(r'^/(@|channel/|c/|user/)', urlparse(url).path):
            raise LinkError("Channel links aren't supported. Paste a video or playlist link instead.")
        layout, noplaylist = _youtube_plan(url, self.s['playlist'])
        self.log(f'Reading {_short(url, 80)}')
        self._report(0.0, 'Reading link…')
        self._download(url, Path(self.s['folder']), output_template(self.s['naming'], layout),
                       self.s['mode'], noplaylist)

    # ---- Spotify -------------------------------------------------------- #
    def _spotify(self, url: str) -> None:
        self.log('Reading Spotify link…')
        self._report(0.0, 'Reading Spotify link…')
        kind, name, tracks = resolve_spotify(url)
        if self.s['mode'] != 'audio':
            self.log('Spotify is audio only, so these are saved as audio.')
        folder = Path(self.s['folder'])
        if kind != 'track':
            folder = folder / sanitize_filename(name or 'Spotify')
            folder.mkdir(parents=True, exist_ok=True)
            self.log(f'Found {len(tracks)} tracks in "{name}".')
            if len(tracks) >= 50:
                self.log('Spotify only shares the first ~100 tracks of a long playlist. '
                         'Split it into smaller playlists if some are missing.', 'warn')
        self.item_total = len(tracks)
        for number, track in enumerate(tracks, 1):
            if self.cancel.is_set():
                raise Cancelled()
            self.item_index = number
            self.label = track.label
            self._report(0.0, f'Finding {_short(track.label)} on YouTube…')
            entry = self._best_match(track)
            if entry is None:
                self.failed += 1
                self.log(f'No good YouTube match for {track.label}', 'err')
                continue
            self.log(f"Matched {track.label} to \"{_short(entry.get('title') or '?', 50)}\" "
                     f"({_fmt_time(entry.get('duration') or 0)})")
            video = entry.get('url') or ''
            if not video.startswith('http'):
                video = f"https://www.youtube.com/watch?v={entry['id']}"
            stem = sanitize_filename(track.label)
            if kind != 'track':
                stem = f'{number:02d} - {stem}'
            files = self._download(video, folder, stem.replace('%', '%%') + '.%(ext)s', 'audio', True)
            if self.s['audio_format'] == 'mp3':
                for path in files:
                    if path.lower().endswith('.mp3'):
                        self._tag(path, track)

    def _search(self, query: str, count: int = 8) -> list:
        cmd = [str(self.tools.ytdlp), '--ignore-config', '--flat-playlist', '--no-warnings', '-J',
               f'ytsearch{count}:{query}']
        for _ in range(3):
            if self.cancel.is_set():
                raise Cancelled()
            code, out, err = run_capture(cmd, timeout=60, env=self.tools.env(), cancel=self.cancel)
            if code == 0 and out.strip():
                try:
                    return [e for e in (json.loads(out).get('entries') or []) if e]
                except ValueError:
                    pass
            self._sleep(2)
        return []

    def _best_match(self, track: Track) -> Optional[dict]:
        best, best_score = None, float('-inf')
        for query in (track.label, f'{track.artist} {track.title} audio'.strip()):
            for entry in self._search(query):
                if not entry.get('id'):
                    continue
                score = score_candidate(entry, track)
                if score > best_score:
                    best, best_score = entry, score
            if best_score >= GOOD_ENOUGH:
                break
        return best if best is not None and best_score >= MIN_SCORE else None

    def _tag(self, path: str, track: Track) -> None:
        """Write Spotify's title / artist / album / cover over whatever YouTube supplied."""
        try:
            from mutagen.id3 import APIC, ID3, ID3NoHeaderError, TALB, TIT2, TPE1
            try:
                tags = ID3(path)
            except ID3NoHeaderError:
                tags = ID3()
            tags.setall('TIT2', [TIT2(encoding=3, text=track.title)])
            if track.artist:
                tags.setall('TPE1', [TPE1(encoding=3, text=track.artist)])
            if track.album:
                tags.setall('TALB', [TALB(encoding=3, text=track.album)])
            if track.cover:
                try:
                    image = _get(track.cover)[1]
                    tags.setall('APIC', [APIC(encoding=3, mime='image/jpeg', type=3, desc='Cover', data=image)])
                except Exception:
                    pass                                  # keep YouTube's thumbnail
            tags.save(path, v2_version=3)
        except Exception as exc:
            self.log(f'Could not write tags: {exc}', 'warn')
