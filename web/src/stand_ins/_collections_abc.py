"""Stand-in for the standard module: only the types that other code checks for."""

from abc import ABCMeta


class Mapping(metaclass=ABCMeta):
    __slots__ = ()


class MutableMapping(Mapping):
    __slots__ = ()


class MutableSequence(metaclass=ABCMeta):
    __slots__ = ()


MutableMapping.register(dict)
MutableSequence.register(list)
