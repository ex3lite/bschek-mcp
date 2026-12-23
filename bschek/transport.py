"""Direct HTTPS to the official API. Paid POSTs are never automatically replayed."""

import urllib.error

from . import worker
from .credentials import Problem, token, valid_token


class ApiError(Problem):
    def __init__(self, status, code, wait=None):
        self.status = status
        self.code = code
        super().__init__(
            f"BSChek {status or ''} {code}" + (f". Retry after {wait} s" if wait else "")
        )


def exchange(q, value):
    try:
        response = worker.send(q, valid_token(value))
        if "error" in response:
            raise ApiError(response.get("status"), response["error"], response.get("retry_after"))
        return response["data"]
    except (OSError, ValueError, TypeError, KeyError, urllib.error.URLError):
        raise Problem(
            "Нет корректного ответа от bsbord.com. Проверьте сеть и системные сертификаты."
        ) from None


def request(action, **kw):
    return exchange({"action": action, **kw}, token())
