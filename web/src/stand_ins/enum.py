"""Stand-in for the standard module: Pillow only names integers with it."""


class IntEnum(int):
    def __init_subclass__(cls):
        for name, value in list(vars(cls).items()):
            if isinstance(value, int) and not name.startswith("_"):
                member = int.__new__(cls, value)
                member.name = name
                member.value = value
                setattr(cls, name, member)
