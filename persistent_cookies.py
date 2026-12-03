"""Load and atomically save a private Netscape-format cookie jar."""

import os
import stat
import tempfile
from http.cookiejar import HTTPONLY_ATTR


def load_cookies(jar, path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Cookie file is not a regular file: {path}")
    os.chmod(path, 0o600)
    jar.load(str(path), ignore_discard=True)


def save_cookies(jar, path):
    for cookie in jar:
        if cookie.discard and cookie.expires == -1:
            cookie.expires = None
        if cookie.has_nonstandard_attr("HttpOnly"):
            cookie.set_nonstandard_attr(HTTPONLY_ATTR, cookie.get_nonstandard_attr("HttpOnly"))
    jar.clear_expired_cookies()
    fd, temporary = tempfile.mkstemp(prefix=".cookies.", dir=str(path.parent))
    try:
        os.close(fd)
        jar.save(temporary, ignore_discard=True)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
