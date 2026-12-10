"""Send credential-bearing requests without forwarding them across redirects."""
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def open_url(request):
    return urllib.request.build_opener(NoRedirect).open(request, timeout=15)


def valid_secret(value):
    """A provider token or code: printable ASCII without spaces, at most 16 KiB."""
    return isinstance(value, str) and 1 <= len(value) <= 16384 and value.isascii() and all(33 <= ord(c) <= 126 for c in value)
