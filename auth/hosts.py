"""The one GitHub and one GitLab host the server administrator trusts with user credentials."""
import os
import re

DEFAULTS = {'github': 'github.com', 'gitlab': 'gitlab.com'}
LABEL = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'


def host(provider):
    """Return the configured DNS name. Requests never choose a host; only server configuration does."""
    value = (os.environ.get(provider.upper() + '_HOST') or DEFAULTS[provider]).lower()
    if len(value) > 253 or not re.fullmatch(LABEL + r'(?:\.' + LABEL + r')+', value):
        raise ValueError(f'{provider.upper()}_HOST must be a DNS name without a scheme, port or path')
    return value


def is_default(provider):
    return host(provider) == DEFAULTS[provider]


def web(provider):
    return 'https://' + host(provider)


def api(provider):
    name = host(provider)
    if provider == 'gitlab':
        return f'https://{name}/api/v4'
    # GitHub.com and GitHub Enterprise Cloud with data residency serve the API from a subdomain.
    if is_default(provider) or name.endswith('.ghe.com'):
        return 'https://api.' + name
    return f'https://{name}/api/v3'


def snapshot_prefix(provider):
    """Repository and project IDs are unique only within one host, so other hosts get their own key space."""
    return f'private/{provider}/' if is_default(provider) else f'private/{provider}/{host(provider)}/'
