"""Exit with an error if the backend or its database is not answering."""
import urllib.request

urllib.request.urlopen(urllib.request.Request(
    'http://127.0.0.1:8000/api/v1/health/', headers={'Host': 'api', 'X-Forwarded-Proto': 'https'}), timeout=8)
