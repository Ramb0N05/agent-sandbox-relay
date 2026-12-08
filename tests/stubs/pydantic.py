# Stub: minimales pydantic-Subset fuer Logiktests (BaseModel mit Field-Validierung)
class ValidationError(Exception):
    pass


def Field(default=None, min_length=None, max_length=None, pattern=None, ge=None, le=None):
    return {"default": default, "min_length": min_length, "max_length": max_length, "pattern": pattern, "ge": ge, "le": le}


class BaseModel:
    def __init__(self, **kw):
        anno = {}
        for klass in reversed(self.__class__.mro()):
            anno.update(getattr(klass, "__annotations__", {}))
        for name, typ in anno.items():
            meta = getattr(self.__class__, name, None)
            if not isinstance(meta, dict):
                meta = {}
            if name not in kw:
                d = meta.get("default")
                if d is None and not isinstance(typ, str) or (isinstance(typ, str) and "None" not in typ):
                    if d is None:
                        d = None
                kw[name] = d
            v = kw[name]
            if v is None:
                continue
            if not isinstance(v, str):
                if isinstance(v, (int, float)) and (meta.get("min_length") or meta.get("max_length")):
                    pass
                continue
            if meta.get("pattern"):
                import re
                if not re.match(meta["pattern"], v):
                    raise ValidationError("pattern %r verletzt: %r" % (meta["pattern"], name))
            if meta.get("min_length") is not None and len(v) < meta["min_length"]:
                raise ValidationError("min_length verletzt: %r" % name)
            if meta.get("max_length") is not None and len(v) > meta["max_length"]:
                raise ValidationError("max_length verletzt: %r" % name)
        for k, v in kw.items():
            setattr(self, k, v)
        self.__dict__.update(kw)
