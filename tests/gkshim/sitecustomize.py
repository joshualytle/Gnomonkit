"""Test-only: in a child process started with GKTEST_SHIM=1 (and this folder on PYTHONPATH), the first import
of gk_grants gets the environment identity (emulate.py), so a subprocess test picks its caller with
CLAUDE_CODE_SESSION_ID as the tests always did. Nothing outside tests/ reads this."""
import importlib.abc
import importlib.machinery
import os
import sys

if os.environ.get("GKTEST_SHIM") == "1":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

    class _Finder(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path, target=None):
            if name != "gk_grants":
                return None
            sys.meta_path.remove(self)
            try:
                spec = importlib.machinery.PathFinder.find_spec(name, path)
            finally:
                sys.meta_path.insert(0, self)
            if spec is None or spec.loader is None:
                return spec
            real = spec.loader.exec_module

            def exec_module(module, _real=real):
                _real(module)
                import emulate
                emulate.install(module)
            spec.loader.exec_module = exec_module
            return spec

    sys.meta_path.insert(0, _Finder())
