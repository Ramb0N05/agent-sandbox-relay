# Stub fastapi.responses
from fastapi import Response


class HTMLResponse(Response):
    def __init__(self, content=None, status_code=200, headers=None):
        super().__init__(content, status_code, headers, media_type="text/html")


class JSONResponse(Response):
    def __init__(self, content=None, status_code=200, headers=None):
        import json as _json
        body = _json.dumps(content, ensure_ascii=False).encode("utf-8")
        super().__init__(body, status_code, headers, media_type="application/json")
        self._content = content


class StreamingResponse(Response):
    def __init__(self, content=None, status_code=200, headers=None, media_type=None):
        self.body = content  # async generator
        self.status_code = status_code
        self.headers = headers or {}
        self.media_type = media_type
