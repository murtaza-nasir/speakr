"""Range responses that seek to the requested byte (#710).

werkzeug serves a byte range through the file wrapper of the WSGI server. When
that wrapper has no seekable(), every byte before the range start is read and
discarded, so the time to the first byte grows with the offset. gunicorn's
FileWrapper has no seekable(). A player that reads the index at the end of a
large video, or seeks near its end, then waits while almost the whole file is
read. The middleware below replaces the server's wrapper class with a subclass
that can seek. The subclass passes the server's own type check, so a full
response is still sent with sendfile().
"""

_SEEKABLE_CLASSES = {}


def _seekable(self):
    filelike = self.filelike
    check = getattr(filelike, "seekable", None)
    if check is not None:
        try:
            return bool(check())
        except (OSError, ValueError):
            return False
    return hasattr(filelike, "seek") and hasattr(filelike, "tell")


def _seek(self, *args):
    return self.filelike.seek(*args)


def _tell(self):
    return self.filelike.tell()


def seekable_wrapper_class(base):
    """The subclass of a server's file wrapper class with seek support."""
    cls = _SEEKABLE_CLASSES.get(base)
    if cls is None:
        cls = type(base.__name__, (base,), {
            "seekable": _seekable, "seek": _seek, "tell": _tell,
            "__module__": __name__,
        })
        _SEEKABLE_CLASSES[base] = cls
    return cls


class SeekableFileWrapperMiddleware:
    """Give the WSGI server's file wrapper seekable(), seek() and tell()."""

    def __init__(self, wsgi_app):
        self.app = wsgi_app

    def __call__(self, environ, start_response):
        wrapper = environ.get("wsgi.file_wrapper")
        if isinstance(wrapper, type) and not hasattr(wrapper, "seekable"):
            environ["wsgi.file_wrapper"] = seekable_wrapper_class(wrapper)
        return self.app(environ, start_response)
