"""WDO: a small BMO-styled window around core.Engine (CustomTkinter)."""
import ctypes
import os
import queue
import subprocess
import sys
import tempfile
import threading
import traceback
from pathlib import Path

# A windowed exe has no console. Give libraries harmless streams to write to.
for _name in ('stdout', 'stderr'):
    if getattr(sys, _name) is None:
        setattr(sys, _name, open(os.devnull, 'w'))


def close_splash() -> None:
    """The exe shows a splash picture while it unpacks. Close it once our window (or an error box) is ready."""
    try:
        import pyi_splash
        pyi_splash.close()
    except Exception:
        pass


_MUTEX = None


def already_running() -> bool:
    """True if another WDO window is open (it is brought to the front). Two copies would fight over the tools folder."""
    global _MUTEX
    if not sys.platform.startswith('win'):
        return False
    try:
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel.CreateMutexW.restype = ctypes.c_void_p
        _MUTEX = kernel.CreateMutexW(None, False, 'Local\\WDO-single-instance')
        if ctypes.get_last_error() != 183:                    # 183 = ERROR_ALREADY_EXISTS
            return False
        user = ctypes.WinDLL('user32', use_last_error=True)
        hwnd = user.FindWindowW(None, 'WDO')
        if hwnd:
            user.ShowWindow(hwnd, 9)                          # SW_RESTORE, in case it was minimised
            user.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def selftest_target():
    """`WDO.exe --selftest FILE` opens the window briefly, exercises every page and writes the result to FILE."""
    if '--selftest' in sys.argv:
        i = sys.argv.index('--selftest')
        return sys.argv[i + 1] if i + 1 < len(sys.argv) else ''
    return None


def report_crash(text: str) -> None:
    """A windowed exe has no console, so a start-up error would vanish. Save it and show it."""
    close_splash()                               # the splash would sit on top of the error box
    target = selftest_target()
    if os.environ.get('WDO_DATA_DIR'):
        folder = Path(os.environ['WDO_DATA_DIR'])
    elif sys.platform.startswith('win'):
        folder = Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'WDO'
    else:
        folder = Path.home() / '.local' / 'share' / 'wdo'
    try:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'crash.log').write_text(text, encoding='utf-8')
    except Exception:
        pass
    if target:                                   # build-time start-up test: report through the file, no dialog
        try:
            Path(target).write_text('FAIL\n' + text, encoding='utf-8')
        except Exception:
            pass
    elif target is None and sys.platform.startswith('win'):
        try:
            ctypes.windll.user32.MessageBoxW(
                0, f'WDO could not start.\n\n{text[-1500:]}\n\nThe same text is saved in:\n{folder}\\crash.log',
                'WDO', 0x10)
        except Exception:
            pass


# Packages this window needs. Running from source (not the exe), missing ones are installed automatically.
REQUIRED = {'customtkinter': 'customtkinter>=5.2.2', 'PIL': 'pillow', 'mutagen': 'mutagen'}


def _importable(name: str) -> bool:
    if name in sys.modules:
        return True
    try:
        import importlib.util
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def _wait_with_window(thread: threading.Thread, text: str) -> None:
    """Show a small 'please wait' window until the thread ends (plain tkinter, so it works before anything is installed)."""
    try:
        import tkinter as tk
        from tkinter import ttk
        win = tk.Tk()
        win.title('WDO')
        win.resizable(False, False)
        tk.Label(win, text=text, padx=24, pady=14, justify='left').pack()
        bar = ttk.Progressbar(win, mode='indeterminate', length=280)
        bar.pack(padx=24, pady=(0, 18))
        bar.start(12)

        def check():
            if thread.is_alive():
                win.after(200, check)
            else:
                win.destroy()
        win.after(200, check)
        win.mainloop()
    except Exception:
        thread.join()


def ensure_requirements() -> None:
    """Running `python app.py` or WDO.pyw: install whatever Python package is missing, then carry on.
    The exe has everything built in, so this does nothing there. Set WDO_NO_PIP=1 to turn it off."""
    if getattr(sys, 'frozen', False) or selftest_target() is not None or os.environ.get('WDO_NO_PIP'):
        return
    missing = [pip_name for module, pip_name in REQUIRED.items() if not _importable(module)]
    if not missing:
        return
    cmd = [sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check', '--quiet']
    if sys.prefix == getattr(sys, 'base_prefix', sys.prefix):      # not inside a venv: avoid needing admin rights
        cmd.append('--user')
    cmd += missing
    outcome = {}

    def install():
        try:
            done = subprocess.run(cmd, capture_output=True, text=True,
                                  creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            outcome['code'], outcome['text'] = done.returncode, (done.stdout or '') + (done.stderr or '')
        except Exception as exc:
            outcome['code'], outcome['text'] = -1, str(exc)

    worker = threading.Thread(target=install, daemon=True)
    worker.start()
    _wait_with_window(worker, 'WDO is installing what it needs (first run only).\nThis takes about a minute.')
    worker.join()
    if outcome.get('code') != 0:
        report_crash('Could not install ' + ', '.join(missing) + '. Check your internet connection and run it again.\n\n'
                     + outcome.get('text', '')[-1200:])
        sys.exit(1)
    try:                                       # a first-time --user install creates a folder Python did not know about
        import importlib
        import site
        user_site = site.getusersitepackages()
        if user_site and os.path.isdir(user_site) and user_site not in sys.path:
            sys.path.append(user_site)
        importlib.invalidate_caches()
    except Exception:
        pass


ensure_requirements()

try:
    import tkinter
    from tkinter import filedialog, messagebox

    import customtkinter as ctk
    from PIL import Image

    import core
except Exception:
    report_crash(traceback.format_exc())
    sys.exit(1)

try:                                           # updating itself is a bonus: if this module is ever missing, WDO still opens
    import updater
except Exception:
    updater = None

ASSETS = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent)) / 'assets'

# Golden palette, sampled from the supplied artwork
BODY, SCREEN, LIMB = '#D9AF51', '#F4ECC5', '#F0D774'
RED, YELLOW, DARK = '#D3122F', '#FFCF33', '#2F2A30'
INK, SLOT = '#321622', '#2B1A24'
SCREEN_DARK, SCREEN_EDGE, LIMB_HI = '#EBDDA8', '#DDC79B', '#F7E59B'
MUTED_INK = '#6B4A2B'          # small text on the cream screen
CAPTION_INK = '#4A2F1A'        # small text on the gold body
CREDIT = 'made by codenamechannox'
TONE = {'info': MUTED_INK, 'ok': '#1E6B34', 'warn': '#9A5B00', 'err': '#B3123A'}

QUALITY_LABEL = {'2160p': '4K'}
QUALITY_VALUE = {v: k for k, v in QUALITY_LABEL.items()}
ONOFF = [(True, 'On'), (False, 'Off')]
OPTIONS = [                                   # (setting, label, [(value, shown text), ...])
    ('audio_format', 'Audio format', [(f, f.upper()) for f in core.AUDIO_FORMATS]),
    ('video_format', 'Video format', [(f, f.upper()) for f in core.VIDEO_FORMATS]),
    ('naming', 'Names', [('title', 'Title'), ('channel', 'Channel+Title')]),
    ('cover_art', 'Cover art', ONOFF),
    ('playlist', 'Playlists', [(False, 'Video only'), (True, 'Whole list')]),
    ('attempts', 'Tries per link', [(n, str(n)) for n in (1, 2, 3, 4, 5, 6, 8)]),
    ('speed_limit', 'Speed limit', [('none', 'None'), ('5M', '5 MB/s'), ('2M', '2 MB/s'),
                                    ('1M', '1 MB/s'), ('500K', '500 KB/s')]),
    ('cookies', 'Cookies', [(b, b.title()) for b in ('none', 'firefox', 'chrome', 'edge', 'brave')]),
    ('channel', 'yt-dlp build', [('stable', 'Stable'), ('nightly', 'Nightly')]),
    ('auto_update', 'Auto-update', ONOFF),
    ('sound', 'Sound', ONOFF),
    ('open_when_done', 'Open when done', ONOFF),
]


def chime(good: bool = True) -> None:
    try:
        import winsound
    except ImportError:
        return

    def play():
        try:
            for freq, ms in ((784, 90), (988, 90), (1319, 170)) if good else ((330, 150), (247, 260)):
                winsound.Beep(freq, ms)
        except Exception:
            pass
    threading.Thread(target=play, daemon=True).start()


def ellipsize(text: str, limit: int = 34) -> str:
    return text if len(text) <= limit else text[:11] + '...' + text[-(limit - 14):]


def style_titlebar(window, caption: str, text: str, border: str) -> None:
    """Windows 11: paint the title bar in the body colour so the whole window looks like one device.
    Older Windows ignores these settings and keeps its normal title bar."""
    if not sys.platform.startswith('win'):
        return
    try:
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())

        def colorref(color: str) -> int:
            r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
            return r | (g << 8) | (b << 16)
        for attribute, color in ((35, caption), (36, text), (34, border)):    # caption, caption text, border
            value = ctypes.c_int(colorref(color))
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value))
    except Exception:
        pass


IMAGES_OK = True       # set once Tk exists. False means "pictures failed to load, use plain buttons"
PROBE_ERROR = ''


def probe_images() -> bool:
    """Try one picture end to end. In a packaged app this is the usual thing to break (Pillow's Tk bridge)."""
    global PROBE_ERROR
    try:
        from PIL import ImageTk
        ImageTk.PhotoImage(Image.new('RGBA', (4, 4)))
        for name in ('face_idle', 'btn_go', 'speaker'):
            Image.open(ASSETS / f'{name}.png').load()
        return True
    except Exception:
        PROBE_ERROR = traceback.format_exc()
        core.file_log('Pictures are off: ' + PROBE_ERROR)
        return False


# --------------------------------------------------------------------------- #
# Widgets
# --------------------------------------------------------------------------- #
def _mono(size: int, bold: bool = True):
    return ctk.CTkFont(family='Consolas', size=size, weight='bold' if bold else 'normal')


class Sprite(ctk.CTkButton):
    """A picture button (BMO's buttons). If pictures can't load it becomes a plain coloured button."""
    _SUFFIX = {'normal': '', 'down': '_down', 'off': '_off'}

    def __init__(self, master, name, size, command, color, label):
        w, h = size[0] + 6, size[1] + 6                       # the artwork carries 3 px of padding per side
        imgs = None
        if IMAGES_OK:
            try:
                imgs = {k: ctk.CTkImage(Image.open(ASSETS / f'{name}{suffix}.png'), size=(w, h))
                        for k, suffix in self._SUFFIX.items()}
            except Exception:
                core.file_log('Button pictures failed: ' + traceback.format_exc())
        if imgs:
            super().__init__(master, text='', image=imgs['normal'], width=w, height=h, fg_color='transparent',
                             hover=False, border_width=0, border_spacing=0, corner_radius=0, command=command)
            self.bind('<ButtonPress-1>', lambda e: self._sp_show('down'))
            self.bind('<ButtonRelease-1>', lambda e: self._sp_show('normal'))
        else:
            super().__init__(master, text=label, width=max(w, 64), height=max(min(h, 44), 30), corner_radius=8,
                             border_width=2, border_color=INK, fg_color=color, hover_color=LIMB_HI,
                             text_color=SCREEN if color in (DARK, RED) else INK, font=_mono(13), command=command)
        self._sp_imgs = imgs or {}
        self._sp_on = True

    def _sp_show(self, state):
        if self._sp_on and self._sp_imgs:
            self.configure(image=self._sp_imgs[state])

    def set_enabled(self, enabled: bool) -> None:
        self._sp_on = enabled
        if self._sp_imgs:
            self.configure(state='normal' if enabled else 'disabled',
                           image=self._sp_imgs['normal' if enabled else 'off'])
        else:
            self.configure(state='normal' if enabled else 'disabled')


class Cycle(ctk.CTkButton):
    """One setting on one line: 'Label: value'. Click to step through the values, like a handheld's menu."""

    def __init__(self, master, label, choices, value, on_change, font, width=176):
        index = next((i for i, (v, _) in enumerate(choices) if v == value), 0)
        super().__init__(master, text=f'{label}: {choices[index][1]}', width=width, height=26, corner_radius=4,
                         border_width=2, border_color=INK, fg_color=LIMB, hover_color=LIMB_HI, text_color=INK,
                         font=font, anchor='w', command=self._cy_next)
        self._cy_label, self._cy_choices, self._cy_on_change, self._cy_i = label, choices, on_change, index

    def _cy_next(self):
        self._cy_i = (self._cy_i + 1) % len(self._cy_choices)
        self.configure(text=f'{self._cy_label}: {self._cy_choices[self._cy_i][1]}')
        self._cy_on_change(self._cy_choices[self._cy_i][0])


class Face(ctk.CTkLabel):
    """The pixel-art face. Moods: idle, busy, think, happy, sad. Plain text faces if pictures can't load."""
    _NAMES = ('idle', 'blink', 'talk1', 'talk2', 'happy', 'sad', 'think')
    _TEXT = {'idle': '^ _ ^', 'blink': '- _ -', 'talk1': '^ o ^', 'talk2': '^ O ^', 'happy': '^ v ^',
             'sad': 'T _ T', 'think': 'o _ o'}

    def __init__(self, master):
        imgs = None
        if IMAGES_OK:
            try:
                imgs = {n: ctk.CTkImage(Image.open(ASSETS / f'face_{n}.png'), size=(60, 42)) for n in self._NAMES}
            except Exception:
                core.file_log('Face pictures failed: ' + traceback.format_exc())
        if imgs:
            super().__init__(master, text='', image=imgs['idle'], width=60, height=42, fg_color='transparent')
        else:
            super().__init__(master, text=self._TEXT['idle'], width=60, height=42, fg_color='transparent',
                             text_color=INK, font=_mono(16))
        self._fc_imgs = imgs or {}
        self._fc_mood = 'idle'
        self._fc_t = 0
        self.after(250, self._fc_tick)

    def set_mood(self, mood: str) -> None:
        self._fc_mood, self._fc_t = mood, 0

    def _fc_tick(self):
        self._fc_t += 1
        mood = self._fc_mood
        if mood == 'busy':
            frame = 'talk1' if self._fc_t % 2 else 'talk2'
        elif mood == 'think':
            frame = 'think' if (self._fc_t // 3) % 2 == 0 else 'blink'
        elif mood in ('happy', 'sad'):
            frame = mood
        else:
            frame = 'blink' if self._fc_t % 16 == 0 else 'idle'
        try:
            if self._fc_imgs:
                self.configure(image=self._fc_imgs[frame])
            else:
                self.configure(text=self._TEXT[frame])
            self.after(250, self._fc_tick)
        except tkinter.TclError:                              # window was closed
            pass


# --------------------------------------------------------------------------- #
# The window
# --------------------------------------------------------------------------- #
class App(ctk.CTk):
    def __init__(self, selftest=None):
        global IMAGES_OK
        ctk.set_appearance_mode('light')
        super().__init__(fg_color=BODY)
        self.selftest = selftest
        self.errors = []                                      # exceptions raised inside callbacks
        core.start_session_log()
        IMAGES_OK = probe_images()
        self.title('WDO')
        self.geometry('440x620')
        self.resizable(False, False)
        if sys.platform.startswith('win'):                    # CustomTkinter resets the icon after 200 ms
            self.after(300, lambda: self._safely(self.iconbitmap, str(ASSETS / 'wdo.ico')))
            self.after(350, self._style_titlebar)
            self.after(1500, self._style_titlebar)
        self.settings = core.load_settings()
        self.events = queue.Queue()
        self.cancel = threading.Event()
        self._manual_update = False                # set by Options > Check for updates, read once by the next check
        self.tools = core.Tools(self.events.put)
        self.engine = None
        self.is_ready = False
        self.working = False
        self.current_page = 'setup'
        self.tool_versions = {}
        self._build_ui()
        self._fit_window()
        self.protocol('WM_DELETE_WINDOW', self._on_close)
        self.after(100, self._poll_events)
        self.after(200, close_splash)
        if selftest is None:
            self.after(400, self._begin_setup)
        else:
            self.after(600, self._selftest_step, 0)

    def report_callback_exception(self, exc, val, tb):
        """Tk calls this when a button or timer callback fails. Log it instead of losing it."""
        text = ''.join(traceback.format_exception(exc, val, tb))
        self.errors.append(text)
        core.file_log('[error] ' + text)
        try:
            self._log(f'Internal error: {val}', 'err')
            self.say('Something went wrong. See the log.', 'err')
        except Exception:
            pass

    def _style_titlebar(self):
        style_titlebar(self, BODY, INK, INK)

    def _fit_window(self):
        """Size the window to its content so nothing is cut off, whatever the fonts and display scaling."""
        try:
            self.update_idletasks()
            scale = float(self._get_window_scaling())
            width, height = round(self.winfo_reqwidth() / scale), round(self.winfo_reqheight() / scale)
            if 400 <= width <= 560 and 520 <= height <= 900:
                self.geometry(f'{width}x{height}')
        except Exception:
            pass

    # ------------------------------------------------------------------ build-time start-up test
    def _selftest_steps(self):
        return [self._toggle_options, self._toggle_log, lambda: self._show_page('setup'),
                lambda: self._show_page('main'), lambda: self._on_mode(self.mode_labels['video']),
                lambda: self._on_mode(self.mode_labels['audio']), lambda: self.face.set_mood('busy'),
                lambda: self.face.set_mood('happy'), lambda: self.btn_go.set_enabled(False),
                lambda: self.btn_go.set_enabled(True)]

    def _selftest_step(self, n):
        steps = self._selftest_steps()
        if n >= len(steps):
            self._finish_selftest()
            return
        try:
            steps[n]()
        except Exception:
            self.errors.append(traceback.format_exc())
        self.after(250, self._selftest_step, n + 1)

    def _finish_selftest(self):
        close_splash()
        self.update_idletasks()
        notes = []
        row = self.bottom_row
        if row.winfo_rooty() + row.winfo_height() > self.winfo_rooty() + self.winfo_height() + 2:
            notes.append('NOTE: the bottom row is cut off at this window size')
        if updater is None:                        # WDO would still run, but the build must not ship a dead updater unnoticed
            self.errors.append('updater.py is missing from this build, so WDO could never update itself.')
        expected = os.environ.get('WDO_EXPECT_REPO', '')           # set by build.py --repo
        if expected and updater is not None and updater.baked_repo() != expected:
            self.errors.append(f'The update address ({expected}) was not built into this program.')
        if self.errors:
            result = 'FAIL\n' + '\n'.join(self.errors)
        elif not IMAGES_OK:
            result = 'OK-PLAIN\nPictures could not be loaded, so plain buttons are used:\n' + PROBE_ERROR
        else:
            result = 'OK'
        try:
            if self.selftest:
                Path(self.selftest).write_text('\n'.join([result] + notes), encoding='utf-8')
        finally:
            self.destroy()

    @staticmethod
    def _safely(fn, *args):
        try:
            fn(*args)
        except Exception:
            pass

    # ------------------------------------------------------------------ layout
    def _build_ui(self):
        def font(size, bold=False):
            return ctk.CTkFont(family='Consolas', size=size, weight='bold' if bold else 'normal')
        self.f_title, self.f_body, self.f_small, self.f_tiny = font(18, True), font(14), font(12), font(11, True)
        self.f_cap = font(12, True)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        plate = ctk.CTkFrame(self, fg_color=BODY, border_width=4, border_color=INK, corner_radius=22)
        plate.grid(row=0, column=0, sticky='nsew', padx=8, pady=8)
        plate.grid_columnconfigure(0, weight=1)

        # the screen
        # No fixed size: the pages sit on top of each other, so the screen is as tall as the tallest one.
        screen = ctk.CTkFrame(plate, fg_color=SCREEN, border_width=4, border_color=INK, corner_radius=12)
        screen.grid(row=0, column=0, sticky='ew', padx=14, pady=(14, 8))
        screen.grid_columnconfigure(0, weight=1)
        screen.grid_rowconfigure(1, weight=1)

        head = ctk.CTkFrame(screen, fg_color='transparent')
        head.grid(row=0, column=0, sticky='ew', padx=12, pady=(10, 0))
        head.grid_columnconfigure(1, weight=1)
        self.face = Face(head)
        self.face.grid(row=0, column=0, rowspan=2, padx=(0, 10))
        ctk.CTkLabel(head, text='WDO', font=self.f_title, text_color=INK, anchor='w').grid(
            row=0, column=1, sticky='sw')
        self.status = ctk.CTkLabel(head, text='Getting ready...', font=self.f_small, text_color=MUTED_INK,
                                   anchor='w', justify='left', wraplength=280)
        self.status.grid(row=1, column=1, columnspan=2, sticky='nw')

        body = ctk.CTkFrame(screen, fg_color='transparent')
        body.grid(row=1, column=0, sticky='nsew', padx=12, pady=(6, 10))
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(0, weight=1)
        self.pages = {}
        for name in ('main', 'options', 'log', 'setup'):
            page = ctk.CTkFrame(body, fg_color='transparent')
            page.grid(row=0, column=0, sticky='nsew')
            page.grid_columnconfigure(0, weight=1)
            self.pages[name] = page
        self._build_main(self.pages['main'])
        self._build_options(self.pages['options'])
        self._build_log(self.pages['log'])
        self._build_setup(self.pages['setup'])

        # the folder slot and the blue log button
        row = ctk.CTkFrame(plate, fg_color='transparent')
        row.grid(row=1, column=0, sticky='ew', padx=18)
        row.grid_columnconfigure(0, weight=1)
        self.slot = ctk.CTkButton(row, text='', height=30, corner_radius=3, fg_color=SLOT, hover_color='#3A2432',
                                  text_color=SCREEN, font=self.f_small, anchor='w', command=self._browse)
        self.slot.grid(row=0, column=0, sticky='ew', padx=(0, 12))
        self.btn_log = Sprite(row, 'btn_log', (28, 28), self._toggle_log, DARK, 'Log')
        self.btn_log.grid(row=0, column=1)
        self._caption(row, 'Saves to this folder. Click to change.', 1, 0, sticky='w', small=True)
        self.cap_log = self._caption(row, 'Log', 1, 1)

        # the button cluster
        cluster = ctk.CTkFrame(plate, fg_color='transparent')
        cluster.grid(row=2, column=0, sticky='ew', padx=18, pady=(6, 0))
        for column in range(4):
            cluster.grid_columnconfigure(column, weight=1)
        self.btn_opts = Sprite(cluster, 'btn_options', (64, 64), self._toggle_options, DARK, 'Options')
        self.btn_cancel = Sprite(cluster, 'btn_cancel', (62, 54), self._cancel_run, DARK, 'Cancel')
        self.btn_open = Sprite(cluster, 'btn_open', (24, 24), self._open_folder, DARK, 'Open')
        self.btn_go = Sprite(cluster, 'btn_go', (80, 80), self._start_download, RED, 'Go')
        for column, button in enumerate((self.btn_opts, self.btn_cancel, self.btn_open, self.btn_go)):
            button.grid(row=0, column=column, pady=(4, 0))
        self.cap_opts = self._caption(cluster, 'Options', 1, 0)
        self._caption(cluster, 'Cancel', 1, 1)
        self._caption(cluster, 'Open', 1, 2)
        self._caption(cluster, 'Download', 1, 3)

        # paste / clear pills, the speaker grid and the credit
        bottom = ctk.CTkFrame(plate, fg_color='transparent')
        bottom.grid(row=3, column=0, sticky='sew', padx=18, pady=(4, 8))
        plate.grid_rowconfigure(3, weight=1)
        bottom.grid_columnconfigure(2, weight=1)
        self.btn_paste = Sprite(bottom, 'btn_paste', (92, 30), self._paste, DARK, 'Paste')
        self.btn_paste.grid(row=0, column=0, padx=(0, 4))
        self.btn_clear = Sprite(bottom, 'btn_clear', (92, 30), self._clear, DARK, 'Clear')
        self.btn_clear.grid(row=0, column=1)
        if IMAGES_OK:
            try:
                speaker = ctk.CTkImage(Image.open(ASSETS / 'speaker.png'), size=(64, 44))
                ctk.CTkLabel(bottom, text='', image=speaker, fg_color='transparent').grid(row=0, column=3, sticky='e')
            except Exception:
                core.file_log('Speaker picture failed: ' + traceback.format_exc())
        self.credit = ctk.CTkLabel(bottom, text=CREDIT, font=self.f_tiny, text_color=CAPTION_INK)
        self.credit.grid(row=1, column=0, columnspan=4, sticky='e')
        self.bottom_row = bottom

        self._refresh_controls()
        self._refresh_slot()
        self._show_page('setup')

    def _caption(self, parent, text, row, column, sticky=None, small=False):
        label = ctk.CTkLabel(parent, text=text, font=self.f_tiny if small else self.f_cap,
                             text_color=CAPTION_INK if small else INK)
        label.grid(row=row, column=column, sticky=sticky, pady=(0, 2))
        return label

    def _field(self, **extra):
        return dict(fg_color=SCREEN_DARK, border_width=2, border_color=INK, text_color=INK, corner_radius=4, **extra)

    def _segmented(self, parent, command):
        return ctk.CTkSegmentedButton(
            parent, values=['-'], command=command, height=30, corner_radius=4, border_width=2, font=self.f_body,
            dynamic_resizing=False,
            fg_color=INK, selected_color=YELLOW, selected_hover_color='#FFDC66', unselected_color=SCREEN_EDGE,
            unselected_hover_color='#D0B47A', text_color=INK)

    def _build_main(self, page):
        page.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(page, text='Paste links, one per line', font=self.f_small, text_color=MUTED_INK,
                     anchor='w').grid(row=0, column=0, sticky='w')
        self.links = ctk.CTkTextbox(page, height=84, font=self.f_small, wrap='none', **self._field())
        self.links.grid(row=1, column=0, sticky='nsew', pady=(2, 8))
        self.mode_seg = self._segmented(page, self._on_mode)
        self.mode_seg.grid(row=2, column=0, sticky='ew')
        self.quality_seg = self._segmented(page, self._on_quality)
        self.quality_seg.grid(row=3, column=0, sticky='ew', pady=(6, 8))
        self.bar = ctk.CTkProgressBar(page, height=16, corner_radius=2, border_width=2, border_color=INK,
                                      fg_color=SCREEN_EDGE, progress_color=RED)
        self.bar.set(0)
        self.bar.grid(row=4, column=0, sticky='ew')
        self.overall = ctk.CTkProgressBar(page, height=6, corner_radius=2, border_width=1, border_color=INK,
                                          fg_color=SCREEN_EDGE, progress_color=LIMB)
        self.overall.set(0)
        self.overall.grid(row=5, column=0, sticky='ew', pady=(4, 0))
        line = ctk.CTkFrame(page, fg_color='transparent')
        line.grid(row=6, column=0, sticky='ew', pady=(4, 0))
        line.grid_columnconfigure(0, weight=1)
        self.detail = ctk.CTkLabel(line, text='', font=self.f_small, text_color=INK, anchor='w', justify='left',
                                   wraplength=270)
        self.detail.grid(row=0, column=0, sticky='w')
        self.tries = ctk.CTkLabel(line, text='', font=self.f_tiny, text_color=TONE['warn'])
        self.tries.grid(row=0, column=1, sticky='e')

    def _build_options(self, page):
        ctk.CTkLabel(page, text='Options', font=self.f_body, text_color=INK, anchor='w').grid(
            row=0, column=0, sticky='w', pady=(0, 4))
        grid = ctk.CTkFrame(page, fg_color='transparent')
        grid.grid(row=1, column=0, sticky='ew')
        for column in range(2):
            grid.grid_columnconfigure(column, weight=1, uniform='opt')
        for n, (key, label, choices) in enumerate(OPTIONS):
            Cycle(grid, label, choices, self.settings[key], lambda value, k=key: self._set_option(k, value),
                  self.f_small).grid(row=n // 2, column=n % 2, padx=2, pady=(0, 6), sticky='ew')
        row = ctk.CTkFrame(page, fg_color='transparent')
        row.grid(row=2, column=0, sticky='ew', pady=(4, 0))
        ghost = dict(height=28, corner_radius=4, border_width=2, border_color=INK, fg_color=SCREEN_EDGE,
                     hover_color='#D0B47A', text_color=INK, font=self.f_small)
        ctk.CTkButton(row, text='Check for updates', width=170, command=self._check_updates, **ghost).pack(side='left')
        ctk.CTkButton(row, text='Repair tools', width=120, command=self._repair, **ghost).pack(side='left', padx=8)

    def _build_log(self, page):
        page.grid_rowconfigure(1, weight=1)
        self.versions = ctk.CTkLabel(page, text=f'WDO {core.APP_VERSION}', font=self.f_tiny, text_color=MUTED_INK,
                                     anchor='w', justify='left', wraplength=350)
        self.versions.grid(row=0, column=0, sticky='w', pady=(0, 4))
        self.logbox = ctk.CTkTextbox(page, height=150, font=self.f_small, wrap='word', state='disabled',
                                     **self._field())
        self.logbox.grid(row=1, column=0, sticky='nsew')
        for tag, color in TONE.items():
            self.logbox.tag_config(tag, foreground=color)
        row = ctk.CTkFrame(page, fg_color='transparent')
        row.grid(row=2, column=0, sticky='ew', pady=(6, 0))
        ghost = dict(height=28, width=110, corner_radius=4, border_width=2, border_color=INK, fg_color=SCREEN_EDGE,
                     hover_color='#D0B47A', text_color=INK, font=self.f_small)
        ctk.CTkButton(row, text='Copy log', command=self._copy_log, **ghost).pack(side='left')
        ctk.CTkButton(row, text='Clear', command=self._clear_log, **ghost).pack(side='left', padx=8)

    def _build_setup(self, page):
        ctk.CTkLabel(page, text='WDO is checking its tools', font=self.f_body, text_color=INK, anchor='w').grid(
            row=0, column=0, sticky='w')
        ctk.CTkLabel(page, text='First launch only: about 130 MB. After that it just updates itself.',
                     font=self.f_small, text_color=MUTED_INK, anchor='w', justify='left', wraplength=340).grid(
            row=1, column=0, sticky='w', pady=(0, 8))
        self.setup_rows = {}
        for n, tool in enumerate(('yt-dlp', 'Deno', 'ffmpeg'), start=2):
            row = ctk.CTkFrame(page, fg_color='transparent')
            row.grid(row=n, column=0, sticky='ew', pady=(0, 8))
            row.grid_columnconfigure(1, weight=1)
            ctk.CTkLabel(row, text=tool, font=self.f_cap, text_color=INK, width=70, anchor='w').grid(row=0, column=0, sticky='w')
            text = ctk.CTkLabel(row, text='Waiting...', font=self.f_small, text_color=MUTED_INK, anchor='w')
            text.grid(row=0, column=1, sticky='w')
            bar = ctk.CTkProgressBar(row, height=8, corner_radius=2, border_width=1, border_color=INK,
                                     fg_color=SCREEN_EDGE, progress_color=RED)
            bar.set(0)
            bar.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(2, 0))
            self.setup_rows[tool] = (text, bar)
        self.setup_note = ctk.CTkLabel(page, text='', font=self.f_small, text_color=TONE['err'], anchor='w',
                                       justify='left', wraplength=340)
        self.setup_note.grid(row=5, column=0, sticky='w')
        self.setup_buttons = ctk.CTkFrame(page, fg_color='transparent')
        ghost = dict(height=28, width=130, corner_radius=4, border_width=2, border_color=INK, fg_color=SCREEN_EDGE,
                     hover_color='#D0B47A', text_color=INK, font=self.f_small)
        ctk.CTkButton(self.setup_buttons, text='Try again', command=self._begin_setup, **ghost).pack(side='left')
        ctk.CTkButton(self.setup_buttons, text='Continue anyway', command=self._continue_anyway, **ghost).pack(
            side='left', padx=8)

    # ------------------------------------------------------------------ pages and controls
    def _show_page(self, name):
        self.current_page = name
        self.pages[name].tkraise()
        self.cap_opts.configure(text='Back' if name == 'options' else 'Options')
        self.cap_log.configure(text='Back' if name == 'log' else 'Log')

    def _home(self):
        return 'main' if self.is_ready else 'setup'

    def _toggle_options(self):
        self._show_page(self._home() if self.current_page == 'options' else 'options')

    def _toggle_log(self):
        self._show_page(self._home() if self.current_page == 'log' else 'log')

    def _sync_buttons(self):
        self.btn_go.set_enabled(self.is_ready and not self.working)
        # Cancel stops a download, or skips a slow launch-time update check
        self.btn_cancel.set_enabled(self.working or (not self.is_ready and self.tools.ytdlp.exists()))

    def say(self, text, tone='info'):
        self.status.configure(text=text, text_color=TONE[tone])

    def _refresh_controls(self):
        s = self.settings
        labels = {'audio': f"{s['audio_format'].upper()} audio", 'video': f"{s['video_format'].upper()} video"}
        self.mode_labels = labels
        self.mode_seg.configure(values=[labels['audio'], labels['video']])
        self.mode_seg.set(labels[s['mode']])
        if s['mode'] == 'audio':
            if s['audio_format'] in ('flac', 'wav'):
                values, current = ['Lossless'], 'Lossless'
            else:
                values, current = [f'{q}k' for q in core.AUDIO_QUALITIES], f"{s['audio_quality']}k"
        else:
            values = [QUALITY_LABEL.get(q, q) for q in core.VIDEO_QUALITIES]
            current = QUALITY_LABEL.get(s['video_quality'], s['video_quality'])
        self.quality_seg.configure(values=values)
        self.quality_seg.set(current)

    def _refresh_slot(self):
        self.slot.configure(text='  ' + ellipsize(self.settings['folder']))

    def _save(self):
        core.save_settings(self.settings)

    def _on_mode(self, label):
        self.settings['mode'] = 'audio' if label == self.mode_labels['audio'] else 'video'
        self._save()
        self._refresh_controls()

    def _on_quality(self, label):
        if label == 'Lossless':
            return
        if self.settings['mode'] == 'audio':
            self.settings['audio_quality'] = label.rstrip('k')
        else:
            self.settings['video_quality'] = QUALITY_VALUE.get(label, label)
        self._save()

    def _set_option(self, key, value):
        self.settings[key] = value
        self._save()
        if key in ('audio_format', 'video_format'):
            self._refresh_controls()

    def _browse(self):
        chosen = filedialog.askdirectory(initialdir=self.settings['folder'] or str(Path.home()))
        if chosen:
            self.settings['folder'] = str(Path(chosen))
            self._save()
            self._refresh_slot()

    def _open_folder(self):
        path = self.settings['folder']
        if not os.path.isdir(path):
            return
        if sys.platform.startswith('win'):
            os.startfile(path)
        else:
            subprocess.run(['open' if sys.platform == 'darwin' else 'xdg-open', path])

    def _paste(self):
        try:
            text = self.clipboard_get().strip()
        except Exception:
            return
        if text and text not in self.links.get('1.0', 'end'):
            self.links.insert('end', ('\n' if self.links.get('1.0', 'end').strip() else '') + text)
        self._show_page(self._home())

    def _clear(self):
        self.links.delete('1.0', 'end')

    def _log(self, text, level='info'):
        self.logbox.configure(state='normal')
        self.logbox.insert('end', text + '\n', level if level in TONE else 'info')
        self.logbox.see('end')
        self.logbox.configure(state='disabled')

    def _version_text(self) -> str:
        parts = [f'WDO {core.APP_VERSION}']
        for label, key in (('yt-dlp', 'ytdlp'), ('Deno', 'deno'), ('ffmpeg', 'ffmpeg')):
            if self.tool_versions.get(key):
                parts.append(f'{label} {self.tool_versions[key]}')
        return '   '.join(parts)

    def _refresh_versions(self):
        self.versions.configure(text=self._version_text())

    def _copy_log(self):
        self.clipboard_clear()
        self.clipboard_append(self._version_text() + '\n\n' + self.logbox.get('1.0', 'end'))
        self.say('Log copied to the clipboard.', 'ok')

    def _clear_log(self):
        self.logbox.configure(state='normal')
        self.logbox.delete('1.0', 'end')
        self.logbox.configure(state='disabled')

    # ------------------------------------------------------------------ setup and updates
    def _begin_setup(self):
        if self.working:
            return
        self.is_ready = False
        self.cancel.clear()
        for tool, (text, bar) in self.setup_rows.items():
            text.configure(text='Waiting...', text_color=MUTED_INK)
            bar.set(0)
        self.setup_note.configure(text='')
        self.setup_buttons.grid_remove()
        installed = self.tools.ytdlp.exists() and self.tools.deno.exists() and self.tools.ffmpeg.exists()
        self._show_page('main' if installed else 'setup')     # first run shows the setup page; later runs stay out of the way
        self.face.set_mood('think')
        self.say('Checking for updates...' if installed else 'Getting the tools WDO needs...')
        self._sync_buttons()
        threading.Thread(target=self._setup_worker, daemon=True).start()

    def _setup_worker(self):
        try:
            result = self.tools.ensure(self.settings, self.cancel)
        except core.Cancelled:
            return
        except Exception as exc:
            result = {'usable': False, 'errors': {'setup': str(exc)}}
        self.events.put({'type': 'ready', 'result': result})
        self._update_check()

    def _update_check(self):
        """After the tools: is there a newer WDO? Quiet unless there is something to say, or the person asked."""
        manual, self._manual_update = self._manual_update, False
        if updater is None or self.cancel.is_set() or not (manual or self.settings.get('auto_update', True)):
            return
        try:
            found = updater.check(force=manual)
        except Exception:
            return
        if found.status in ('available', 'current', 'error'):          # 'off' and 'throttled' have nothing to say
            self.events.put({'type': 'update', 'state': found.status, 'update': found.update,
                             'message': found.message, 'manual': manual})

    def _on_setup_event(self, event):
        row = self.setup_rows.get(event['tool'])
        if row:
            text, bar = row
            color = {'ok': TONE['ok'], 'error': TONE['err']}.get(event['state'], INK)
            text.configure(text=event['text'][:44], text_color=color)
            if event['fraction'] is not None:
                bar.set(event['fraction'])
        if self.current_page != 'setup' and event['state'] == 'working':
            self.say(f"{event['tool']}: {event['text']}"[:40])

    def _on_ready(self, result):
        errors = result.get('errors', {})
        for tool, message in errors.items():
            self._log(f'{tool}: {message}', 'err')
        if result.get('usable'):
            self.is_ready = True
            self.tool_versions = {k: result.get(k) for k in ('ytdlp', 'deno', 'ffmpeg')}
            self._refresh_versions()
            self.face.set_mood('idle')
            self.say('Ready. Paste a link.' if not errors else 'Ready, but a tool is missing. See the log.',
                     'info' if not errors else 'warn')
            if self.current_page in ('setup', 'main'):
                self._show_page('main')
        else:
            self.face.set_mood('sad')
            self.say("WDO couldn't get its tools.", 'err')
            self.setup_note.configure(text='Check your internet connection, then try again.\n' +
                                      '\n'.join(f'{k}: {v}' for k, v in errors.items())[:200])
            self.setup_buttons.grid(row=6, column=0, sticky='w', pady=(8, 0))
            self._show_page('setup')
        self._sync_buttons()

    def _continue_anyway(self):
        if self.tools.ytdlp.exists():
            self.is_ready = True
            self.say('Ready (tools may be out of date).', 'warn')
            self.face.set_mood('idle')
            self._show_page('main')
            self._sync_buttons()

    def _check_updates(self):
        if self.working:
            messagebox.showinfo('WDO', 'Wait for the current download to finish first.')
            return
        self._manual_update = True
        self._begin_setup()

    def _on_update_event(self, event):
        state = event['state']
        if state == 'available':
            self._offer_update(event['update'])
        elif state == 'progress':
            self.say(f"Updating WDO... {event['percent']}%")
        elif state == 'ready':                                         # the new Setup is running: get out of its way
            self.say('Restarting to finish the update...', 'ok')
            self.after(300, self._on_close)
        elif state in ('cancelled', 'failed'):
            if state == 'failed':
                self._log(f"Update failed: {event['message']}", 'err')
            self.face.set_mood('idle')
            self.say("Couldn't update WDO. See the log." if state == 'failed' else 'Update skipped. Ready.',
                     'warn' if state == 'failed' else 'info')
            self.is_ready = True
            self._sync_buttons()
        elif state == 'current':
            if event.get('message'):
                self._log(f"Update check: {event['message']}")
            if event.get('manual'):
                self.say(f'WDO {core.APP_VERSION} is the latest version.', 'ok')
        elif state == 'error':
            self._log(f"Update check: {event['message']}", 'warn')
            if event.get('manual'):
                self.say("Couldn't check for a WDO update.", 'warn')

    def _offer_update(self, update):
        if self.working:                                               # never interrupt a download: the next start asks again
            return
        notes = '\n'.join(line for line in update.notes.splitlines() if line.strip())[:400]
        question = f'WDO {update.version} is available (this is {core.APP_VERSION}).'
        if notes:
            question += f'\n\n{notes}'
        if messagebox.askyesno('WDO', question + '\n\nUpdate now? WDO restarts by itself.'):
            self._start_update(update)

    def _start_update(self, update):
        self.is_ready = False                                          # like a launch-time check: Cancel skips it
        self.cancel.clear()
        self.face.set_mood('think')
        self.say('Updating WDO... 0%')
        self._sync_buttons()
        threading.Thread(target=self._update_worker, args=(update,), daemon=True).start()

    def _update_worker(self, update):
        def progress(done, total):
            self.events.put({'type': 'update', 'state': 'progress', 'percent': int(done * 100 / total) if total else 0})
        try:
            setup = updater.download(update, progress, self.cancel)
            started = updater.apply(setup)
        except core.Cancelled:
            self.events.put({'type': 'update', 'state': 'cancelled'})
            return
        except Exception as exc:
            self.events.put({'type': 'update', 'state': 'failed', 'message': str(exc)})
            return
        self.events.put({'type': 'update', 'state': 'ready'} if started else
                        {'type': 'update', 'state': 'failed', 'message': 'The update could not be started.'})

    def _repair(self):
        if self.working:
            messagebox.showinfo('WDO', 'Wait for the current download to finish first.')
            return
        if messagebox.askyesno('WDO', 'Download yt-dlp, Deno and ffmpeg again?'):
            self.tools.repair()
            self._begin_setup()

    # ------------------------------------------------------------------ downloading
    def _start_download(self):
        urls = [line.strip() for line in self.links.get('1.0', 'end').splitlines() if line.strip()]
        if not urls:
            self.say('Paste a link first.', 'warn')
            self._show_page('main')
            return
        folder = Path(self.settings['folder']).expanduser()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror('WDO', f"Can't use that folder:\n{exc}")
            return
        self._save()
        self.cancel.clear()
        self.working = True
        self.engine = core.Engine(dict(self.settings), self.tools, self.events.put, self.cancel)
        self.bar.set(0)
        self.overall.set(0)
        self.detail.configure(text='')
        self.tries.configure(text='')
        self.face.set_mood('busy')
        self.say('Working on it...')
        self._show_page('main')
        self._sync_buttons()
        threading.Thread(target=self._work, args=(urls,), daemon=True).start()

    def _work(self, urls):
        engine = self.engine
        try:
            engine.run(urls)
        except Exception as exc:                      # last-resort guard so the window never stays busy
            self.events.put({'type': 'log', 'text': f'Unexpected error: {exc}', 'level': 'err'})
        self.events.put({'type': 'done', 'ok': engine.ok, 'failed': engine.failed,
                         'channel': engine.channel_changed, 'version': self.tools.ytdlp_version()})

    def _cancel_run(self):
        if self.working:
            self.cancel.set()
            if self.engine:
                self.engine.kill()
            self.say('Cancelling...', 'warn')
        elif not self.is_ready and self.tools.ytdlp.exists():
            self.cancel.set()                         # skip the update check and use what is installed
            self._continue_anyway()

    def _on_done(self, event):
        self.working = False
        cancelled = self.cancel.is_set()
        ok, failed = event['ok'], event['failed']
        if event.get('channel'):
            self.settings['channel'] = event['channel']
            self._save()
        if event.get('version'):
            self.tool_versions['ytdlp'] = event['version']
            self._refresh_versions()
        self.tries.configure(text='')
        if cancelled:
            self.face.set_mood('idle')
            self.say('Cancelled.', 'warn')
        elif failed == 0 and ok:
            self.face.set_mood('happy')
            self.say(f'All done: {ok} saved.', 'ok')
            self.bar.set(1)
            self.overall.set(1)
        elif ok == 0:
            self.face.set_mood('sad')
            self.say(f'Nothing saved, {failed} failed. See the log.' if failed else 'Nothing to save.', 'err')
        else:
            self.face.set_mood('idle')
            self.say(f'Finished: {ok} saved, {failed} failed. See the log.', 'warn')
        if cancelled or failed or not ok:                    # only a clean finish leaves the bars full
            self.bar.set(0)
            self.overall.set(0)
        self.detail.configure(text='')
        if not cancelled:
            if self.settings['sound']:
                chime(failed == 0 and ok > 0)
            if self.settings['open_when_done'] and ok:
                self._open_folder()
        self.after(9000, lambda: self.face.set_mood('idle') if not self.working else None)
        self._sync_buttons()

    # ------------------------------------------------------------------ event pump
    def _poll_events(self):
        latest_progress = None
        try:
            while True:
                event = self.events.get_nowait()
                kind = event['type']
                if kind == 'log':
                    self._log(event['text'], event.get('level', 'info'))
                elif kind == 'progress':
                    latest_progress = event
                elif kind == 'attempt':
                    self.tries.configure(text=f"Try {event['n']} of {event['of']}" if event['n'] > 1 else '')
                elif kind == 'setup':
                    self._on_setup_event(event)
                elif kind == 'ready':
                    self._on_ready(event['result'])
                elif kind == 'update':
                    self._on_update_event(event)
                elif kind == 'done':
                    latest_progress = None
                    self._on_done(event)
        except queue.Empty:
            pass
        if latest_progress and self.working:
            self.bar.set(latest_progress['item'])
            self.overall.set(latest_progress['overall'])
            self.detail.configure(text=latest_progress['text'])
        self.after(100, self._poll_events)

    def _on_close(self):
        self.cancel.set()
        if self.engine:
            self.engine.kill()
        self.destroy()


def main():
    target = selftest_target()
    try:
        if target is None and already_running():        # a second double-click just brings the first window forward
            close_splash()
            return
        if target is not None:                          # the build's start-up test must never touch real settings
            os.environ['WDO_DATA_DIR'] = tempfile.mkdtemp(prefix='wdo_selftest_')
        if sys.platform.startswith('win'):
            try:                                        # lets the taskbar show our icon instead of Python's
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('wdo.app')
            except Exception:
                pass
        App(selftest=target).mainloop()
    except Exception:
        report_crash(traceback.format_exc())
        sys.exit(1)


if __name__ == '__main__':
    main()
