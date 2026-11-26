# WDO

Paste YouTube, YouTube Music or Spotify links, press the red button, get MP3 or MP4 files.
A small golden handheld-style window that looks after its own tools.

## Get the installer (once, about 5 minutes)

You need Python only to *build* the installer. The people who use WDO need nothing: no Python, no extras.

1. Install **Python 3.10 or newer** from https://www.python.org/downloads/ and tick **Add python.exe to PATH**.
2. **Extract the whole zip**, then double-click **build_setup.bat** (running it from inside the zip window does not work).
3. Wait a few minutes. The `release` folder opens with one file: **WDO-Setup.exe**. That is the file to share.

The build tests everything it makes: it starts the app in test mode, then runs the installer for real in a temporary
folder (install, start the installed copy, uninstall). If a build will not start it automatically tries simpler ones,
and it never hands you a file that has not worked. All temporary files stay in the `_build` folder (safe to delete) and
the story of the build is saved in `_build\build.log`. If anything fails, send me that file.

Want the app on its own, without an installer? `build_setup.bat --portable` also puts `WDO-portable.exe` in `release`.

## What Setup does

Double-click **WDO-Setup.exe**, press **Install**, then **Start WDO**. That is the whole thing: no other file, no Python,
no administrator password and no UAC prompt, because it installs for your Windows account only. It:

- puts the app in `%LOCALAPPDATA%\Programs\WDO`,
- adds a Start menu entry and a desktop shortcut,
- adds WDO to Windows Settings > Apps > Installed apps, with its version, publisher and an uninstaller,
- downloads the tools WDO needs (yt-dlp, Deno, ffmpeg, about 130 MB) so the first launch is instant.

Want something different? Press **Options** before installing to pick another folder, skip the desktop shortcut, or
leave the tools for WDO to fetch the first time it starts.

| What | Where |
|---|---|
| The app (`WDO.exe`, `uninstall.exe`) | `%LOCALAPPDATA%\Programs\WDO` |
| Tools, settings, logs | `%LOCALAPPDATA%\WDO` (kept apart from the app, and kept when you update) |

**Updating:** WDO can update itself (see *Updates* below). You can also run a newer WDO-Setup.exe by hand: it closes WDO if it is
running, replaces the program, and keeps your settings and tools.

**Uninstalling:** Settings > Apps > Installed apps > WDO > Uninstall. A tick box also removes your settings and
downloaded tools. Nothing is left behind otherwise.

**For scripts:** `WDO-Setup.exe --silent` installs without a window. Switches: `--dir "C:\Some\Folder"`, `--no-desktop`,
`--no-components`, `--no-launch`. `uninstall.exe --uninstall --silent` removes it (add `--purge` to delete settings and tools too).

## Run without installing

Build with `build_setup.bat --portable` and use **WDO-portable.exe** from the `release` folder anywhere you like.
For development, double-click **src\WDO.pyw**: it installs the Python packages it needs by itself, then runs without a
console window. (Do not double-click `app.py`: that one opens a console.)

## If something does not open

- **The build says it works but the exe will not start on its own.** Windows Security or another antivirus may be blocking
  an exe that is not code-signed. Open Windows Security > Virus & threat protection > Protection history, restore WDO and
  choose Allow. `build_setup.bat --folder` makes the app as a folder, which is flagged less often (the installer
  is still one file).
- **Windows shows an error box.** It contains the reason. The same text is saved as `crash.log` or `setup-crash.log`
  in `%LOCALAPPDATA%\WDO`.
- **It opens with plain coloured buttons and a text face.** The pictures could not load on this PC, so WDO falls back
  to a simpler look and works the same. The reason is in `%LOCALAPPDATA%\WDO\logs\last-session.log`.
- **Anything else.** Open the Log (the ringed button), press **Copy log**, then paste it into a message.
  The copy starts with the WDO, yt-dlp, Deno and ffmpeg versions. Setup's own log is `%LOCALAPPDATA%\WDO\logs\setup.log`.

## First launch

WDO keeps its tools in `%LOCALAPPDATA%\WDO\bin`: yt-dlp, Deno (YouTube's JavaScript challenges) and
ffmpeg, about 130 MB once (Setup downloads them for you, or WDO does on its first launch). After that, every launch:

- checks yt-dlp for a newer version and installs it (stable or nightly, your choice in Options),
- checks Deno every two weeks and ffmpeg every four months,
- lets you skip a slow check with the triangle button.

Options > **Repair tools** downloads everything again. The app itself never needs rebuilding for YouTube changes.

## The buttons

| Button | What it does |
|---|---|
| Red circle | Download |
| Triangle | Cancel (also skips a slow update check) |
| D-pad | Options, press again to go back |
| Ringed circle | Log. It lists the WDO, yt-dlp, Deno and ffmpeg versions and has a Copy log button |
| Small dot | Open the download folder |
| Dark slot | Shows the download folder, click to change it |
| Paste / Clear | Paste a link from the clipboard, clear the box |

On Windows 11 the title bar takes the gold colour of the body. Older Windows keeps its normal title bar.

## When a download fails

YouTube currently returns intermittent "HTTP 403" errors that go away on a retry. WDO retries up to
**Tries per link** times (default 5) and changes how it talks to YouTube each time: standard settings,
the web embedded client, the TV client over IPv4, then slow and gentle mode. It also:

- fixes YouTube's JavaScript challenge when it breaks: newer yt-dlp, then the nightly build, then a fresh Deno,
- skips cover art if that is what failed, drops browser cookies it cannot read, reinstalls a missing ffmpeg,
- redoes only the failed videos of a playlist,
- gives up straight away on errors a retry cannot fix (private, removed, copyright-blocked videos).

"YouTube wants proof you're not a bot" is the one it cannot always beat alone: set
Options > **Cookies** to a browser where you are signed in to YouTube (Firefox is the most reliable).

## Options

Each option is one button. Click it to step to the next value.

| Option | Choices |
|---|---|
| Audio format | MP3, M4A, OPUS, FLAC, WAV |
| Video format | MP4, MKV |
| Names | Title, or Channel+Title |
| Cover art | On or Off (tags and a square-cropped cover for audio) |
| Playlists | Video only, or the whole list when a video link sits inside one |
| Tries per link | 1 to 8 |
| Speed limit | None, 5, 2, 1 MB/s or 500 KB/s |
| Cookies | None, Firefox, Chrome, Edge, Brave |
| yt-dlp build | Stable or Nightly |
| Auto-update | Check for updates at launch (the tools, and WDO itself once you have set up *Updates*) |
| Sound | A short chime when finished |
| Open when done | Open the folder when downloads finish |

Quality is chosen on the main screen: 128 to 320 kbps for MP3 and M4A (YouTube's own audio is roughly
128 to 160 kbps, so 192 is plenty), or 360p to 4K and Best for video. MP4 up to 1080p is H.264 + AAC and plays
everywhere. 1440p, 4K and Best use VP9 or AV1, which VLC and modern browsers play.

## Spotify

Spotify's audio is DRM-protected and WDO does not touch it. It reads title, artist, length and cover from
Spotify's public embed page, finds the best match on YouTube, saves that, and (for MP3) writes Spotify's tags and cover.
The audio quality is YouTube's, an occasional track matches the wrong version (the log shows which video it used),
Spotify only exposes about the first 100 tracks of a long playlist, and private playlists cannot be read.
Spotify links are always saved as audio.

## Updates

WDO keeps yt-dlp, Deno and ffmpeg up to date by itself. For WDO itself, the **installed** copy looks for a newer release on
GitHub when it starts (at most once a day, and only while Auto-update is On) and whenever you press Options > Check for updates.
When there is one, it shows what is new and asks. Press **Yes** and WDO downloads the new Setup, closes, and a small
*Updating WDO* window installs it and starts the new version. Your settings and tools are kept. If an update fails, the old
WDO is started again, so you are never left without it. The portable exe and a run from source never update themselves.

Updates are switched on by a build that has your repository name built in (the GitHub workflow in the next section does
that for you). Any other build leaves them off, so nothing changes before then.

## Publishing updates on GitHub

The included workflow (`.github/workflows/release.yml`) lets GitHub build WDO-Setup.exe for you and attach it to a
release: nothing to edit, nothing to build on your PC.

One time:

1. Create a repository on github.com. It must be **public**: a private one cannot be read without signing in.
2. Upload this folder to it (*Add file* > *Upload files*, then drag the folder's contents in; leave out `_build` and
   `release` if they exist). If the website skips the `.github` folder, use *Add file* > *Create new file*, type
   `.github/workflows/release.yml` as the name, and paste in the contents of that file.

For every new version:

1. Raise `APP_VERSION` in `src\core.py` (for example to `'1.3.0'`) and save the change on GitHub.
2. Open *Releases* > *Draft a new release*, create the tag `v1.3.0` (a `v` plus the same number), write a few lines about
   what is new (people read them before they update), and publish.
3. Wait about five minutes. GitHub builds and tests the installer and attaches `WDO-Setup.exe` to the release (the
   *Actions* tab shows how far it is). Installed copies are offered the new version the next time they start.

Give new users the `WDO-Setup.exe` from your release page. The repository name is built into the program, so installed
copies know where to look. The build refuses a tag that does not match `APP_VERSION`, because that would make everyone
see the same update again and again.

To try the build without publishing anything, open the *Actions* tab, pick *Release* and press *Run workflow*: the
installer then appears as a download on that run's page.

Prefer to build on your own PC? `build_setup.bat --repo yourname/WDO` builds the same installer with the repository name
built in; attach `release\WDO-Setup.exe` to the release yourself. Only plain version tags such as `v1.3.0` count: drafts,
pre-releases and names like `beta` are ignored. If you use Git, the included `.gitignore` keeps `_build/` and `release/`
out of the repository.

## Files in this folder

| Path | What it is |
|---|---|
| `build_setup.bat` | The one thing to double-click: builds WDO-Setup.exe |
| `src/` | The program: `app.py` (window), `core.py` (download engine), `installer.py` (setup and uninstall wizard), `updater.py` (updates from GitHub), `theme.py` (colours they share), `WDO.pyw` (runs from source without a console window) and `assets/` (pictures and the icon, bundled into the exes) |
| `tools/` | Build-only files: `build.py`, `requirements.txt`, the splash screens. Users never see these |
| `.github/workflows/release.yml` | Lets GitHub build and publish the installer when you make a release |
| `.gitignore`, `.gitattributes` | Keep `_build/` and `release/` out of Git, and keep `build_setup.bat` in Windows line endings |
| `release/` | Created by the build. Holds the finished `WDO-Setup.exe` and nothing else |
| `_build/` | Created by the build. Temporary files and `build.log`. Safe to delete |

Windows SmartScreen may warn about the exes because they are not code-signed. Choose *More info*, then *Run anyway*.
You built them yourself from the source in this folder. (A paid code-signing certificate is the only way to remove that warning.)

## Notes

- YouTube and Spotify terms restrict downloading. Use this for content you have the right to save
  (your own uploads, Creative Commons, public domain, or where your local law allows personal copies).
- The icon is the golden character artwork supplied by the user. The layout is inspired by BMO from Adventure Time
  (Cartoon Network).

Made by codenamechannox.
