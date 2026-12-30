"""Stand-in for the standard module: there are no files in a browser."""

environ = {}


class PathLike:
    pass


class path:
    @staticmethod
    def splitext(name):
        stem, dot, extension = name.rpartition(".")
        return (stem, dot + extension) if stem else (name, "")
