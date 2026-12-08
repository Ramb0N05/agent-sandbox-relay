# Stub fastapi.security
class HTTPBasic:
    def __init__(self, auto_error=True):
        self.auto_error = auto_error


class HTTPBasicCredentials:
    def __init__(self, username="", password=""):
        self.username = username
        self.password = password
