"""Send credential-bearing requests without forwarding them across redirects."""
import urllib.error
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def open_url(request):
    return urllib.request.build_opener(NoRedirect).open(request, timeout=15)


RATE_LIMIT_MESSAGE = 'The source API rate limit was reached. Try again after it resets.'


def rate_limited(error):
    """Whether a provider refused a request over a rate limit. GitHub also answers 403 for that."""
    if not isinstance(error, urllib.error.HTTPError):
        return False
    if error.code == 429:
        return True
    return error.code == 403 and (error.headers.get('x-ratelimit-remaining') == '0' or bool(error.headers.get('retry-after')) or b'rate limit' in error.read(65536).lower())


def valid_secret(value):
    """A provider token or code: printable ASCII without spaces, at most 16 KiB."""
    return isinstance(value, str) and 1 <= len(value) <= 16384 and value.isascii() and all(33 <= ord(c) <= 126 for c in value)
