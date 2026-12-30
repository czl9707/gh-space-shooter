"""Stand-in for the standard module: Pillow only logs debugging details."""


class Logger:
    def debug(self, message, *args):
        pass


def getLogger(name):
    return Logger()
