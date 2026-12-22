"""Reads the YouTube sign-in from a browser on this computer, using yt-dlp's cookie reader.

yt-dlp is pinned in requirements.txt because this uses two of its private functions.
"""

import functools
from pathlib import Path

from yt_dlp import cookies

from importer import ImportProblem

NAMES = {"chrome": "Chrome", "safari": "Safari", "firefox": "Firefox", "edge": "Edge"}


def youtube_cookie(jar):
    """The Cookie header a browser would send to music.youtube.com. Every other site is dropped."""
    found = {}
    for c in jar:
        if c.domain in (".youtube.com", "music.youtube.com", ".music.youtube.com") and c.path == "/" and c.value:
            found[c.name] = c.value
    return "; ".join(f"{k}={v}" for k, v in found.items()) if "__Secure-3PAPISID" in found else None


def _profiles(browser):
    if browser not in ("chrome", "edge"):
        return [None]
    root = Path(cookies._get_chromium_based_browser_settings(browser)["browser_dir"])
    files = [*root.glob("*/Cookies"), *root.glob("*/Network/Cookies")]
    files.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    return list(dict.fromkeys(str(root / f.relative_to(root).parts[0]) for f in files))


def signins(browser):
    """One Cookie header for each browser profile signed in to YouTube."""
    if browser not in NAMES:
        raise ImportProblem("Unknown browser.")
    name = NAMES[browser]
    ask_mac = cookies._get_mac_keyring_password
    # Ask for the Mac password once, not once per profile
    cookies._get_mac_keyring_password = functools.lru_cache(ask_mac)
    found, problem = [], None
    try:
        profiles = _profiles(browser)
        if not profiles:
            raise FileNotFoundError
        for profile in profiles:
            try:
                header = youtube_cookie(cookies.extract_cookies_from_browser(browser, profile))
            except Exception as e:
                problem = e
                continue
            if header and header not in found:
                found.append(header)
        if not found and problem:
            raise problem
    except PermissionError:
        raise ImportProblem(f"Your computer didn't let the app read {name}'s sign-in. Try Chrome instead.") from None
    except (FileNotFoundError, ValueError):
        raise ImportProblem(f"Couldn't find {name} on this computer.") from None
    except Exception:
        raise ImportProblem(f"Couldn't read {name}'s sign-in. Try another browser.") from None
    finally:
        cookies._get_mac_keyring_password = ask_mac
    if not found:
        raise ImportProblem(
            f"No YouTube sign-in found in {name}. Open music.youtube.com in {name} and sign in, then try again. "
            "If your Mac asked for a password, it needs your Mac login password.")
    return found
