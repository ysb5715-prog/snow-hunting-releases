"""Shared, original SB branding for source, frozen app and updater."""
import ctypes
from pathlib import Path
import sys
from PIL import Image, ImageTk

APP_ID = "SB.SnowHunting.Desktop"


def resource(name):
    return Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "assets" / name


def prepare_process():
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)


def logo_photo(root, size):
    with Image.open(resource("icon_2.png")) as original:
        logo = original.convert("RGBA")
    logo.thumbnail(size, Image.Resampling.LANCZOS)
    return ImageTk.PhotoImage(logo, master=root)


def apply_icon(root):
    root._sb_icon = logo_photo(root, (256, 256))
    root.iconphoto(True, root._sb_icon)
    if sys.platform == "win32":
        path = str(resource("snow_hunting.ico"))
        root.iconbitmap(default=path)
        root.iconbitmap(path)
