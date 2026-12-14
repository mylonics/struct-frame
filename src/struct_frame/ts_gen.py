#!/usr/bin/env python3
"""TypeScript output of the shared TypeScript/JavaScript generator (``ts_js_gen``)."""

from struct_frame.ts_js_gen import TS, FileGen, TestGen


def _class_based_only(use_class_based):
    if not use_class_based:
        raise ValueError('use_class_based=False is no longer supported: '
                         'the Struct-based output had no runtime')


class FileTsGen():
    @staticmethod
    def generate(package, use_class_based=True, packages=None, equality=False):
        """The ``<package>.structframe.ts`` module for a package (a generator of strings)."""
        _class_based_only(use_class_based)
        return FileGen.generate(TS, package, packages=packages, equality=equality)


class TestTsGen():
    @staticmethod
    def generate(package, imported_packages=None):
        """The runnable ``test_roundtrip_<package>.ts`` for a package."""
        return TestGen.generate(TS, package, imported_packages=imported_packages)
