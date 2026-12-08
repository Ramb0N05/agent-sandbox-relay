# Stub: minimales fastapi-Subset fuer Logiktests ohne installiertes Paket (nicht deployen)
class HTTPException(Exception):
    def __init__(self, status_code, detail=None, headers=None):
        self.status_code = status_code
        self.detail = detail
        self.headers = headers or {}
        super().__init__(status_code, detail)


class Header:
    def __init__(self, default=None, **kw):
        self.default = default


def Depends(x):
    return x


class _Client:
    def __init__(self, host):
        self.host = host


class _Url:
    def __init__(self, path):
        self.path = path


class Request:
    def __init__(self, client_host="10.0.0.1", headers=None, path="/", body=b"", disconnected=False):
        self.client = _Client(client_host)
        self.headers = headers if headers is not None else {}
        self.url = _Url(path)
        self._body = body
        self._disconnected = disconnected

    async def body(self):
        return self._body

    async def is_disconnected(self):
        return self._disconnected


class Response:
    def __init__(self, content=None, status_code=200, headers=None, media_type=None):
        self.body = content
        self.status_code = status_code
        self.headers = headers or {}
        self.media_type = media_type

    def __getitem__(self, k):
        # Test-Komfort: Response wie Dict (JSON-Body)
        import json as _json
        return _json.loads(self.body)[k]


class _Routes:
    def __init__(self):
        self.routes = []

    def _add(self, method, path, fn, **kw):
        self.routes.append((method, path, fn))
        return fn

    def get(self, path, **kw):
        return lambda fn: self._add("GET", path, fn, **kw)

    def post(self, path, **kw):
        return lambda fn: self._add("POST", path, fn, **kw)

    def patch(self, path, **kw):
        return lambda fn: self._add("PATCH", path, fn, **kw)

    def delete(self, path, **kw):
        return lambda fn: self._add("DELETE", path, fn, **kw)

    def include_router(self, other):
        self.routes.extend(other.routes)


class APIRouter(_Routes):
    pass


class FastAPI(_Routes):
    def on_event(self, name):
        return lambda fn: fn

    def __init__(self, **kw):
        super().__init__()
        self.kw = kw
