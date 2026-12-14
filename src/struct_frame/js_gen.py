#!/usr/bin/env python3
"""JavaScript output of the shared TypeScript/JavaScript generator (``ts_js_gen``)."""

from struct_frame.ts_js_gen import JS, FileGen, TestGen


def _class_based_only(use_class_based):
    if not use_class_based:
        raise ValueError('use_class_based=False is no longer supported: '
                         'the Struct-based output had no runtime')


class FileJsGen():
    @staticmethod
    def generate(package, use_class_based=True, packages=None, equality=False):
        """The ``<package>.structframe.js`` module for a package (a generator of strings)."""
        _class_based_only(use_class_based)
        return FileGen.generate(JS, package, packages=packages, equality=equality)


class TestJsGen():
    @staticmethod
    def generate(package, imported_packages=None):
        """The runnable ``test_roundtrip_<package>.js`` for a package."""
        return TestGen.generate(JS, package, imported_packages=imported_packages)
