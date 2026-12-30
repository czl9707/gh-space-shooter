"""Stand-in for the standard module, with only the plain form of the encoding."""

from binascii import a2b_base64, b2a_base64


def b64encode(data):
    return b2a_base64(data, newline=False)


def b64decode(text):
    return a2b_base64(text)
