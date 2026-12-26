"""Every module and every public class, function and method has a docstring.

The code reference (tools/build_api_docs.sh, pdoc) is built from these
docstrings, so a missing one leaves a gap in it.
"""
import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[2] / 'src' / 'sonoscdplayer'
MODULES = sorted(PACKAGE.rglob('*.py'))
DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def public_definitions_without_docstring(tree):
    """Names of public top-level definitions and public methods of public
    classes that have no docstring."""
    missing = []
    for node in tree.body:
        if not isinstance(node, DEFINITIONS) or node.name.startswith('_'):
            continue
        if ast.get_docstring(node) is None:
            missing.append(node.name)
        if isinstance(node, ast.ClassDef):
            missing += [f'{node.name}.{method.name}' for method in node.body
                        if isinstance(method, DEFINITIONS[:2])
                        and not method.name.startswith('_')
                        and ast.get_docstring(method) is None]
    return missing


def test_the_package_is_found():
    assert len(MODULES) > 100


@pytest.mark.parametrize('module_path', MODULES,
                         ids=[str(path.relative_to(PACKAGE)) for path in MODULES])
def test_module_and_public_names_have_docstrings(module_path):
    tree = ast.parse(module_path.read_text(encoding='utf-8'))
    assert ast.get_docstring(tree), 'module docstring missing'
    assert public_definitions_without_docstring(tree) == []


def test_the_check_finds_a_missing_docstring():
    tree = ast.parse('class Shown:\n    """Doc."""\n    def method(self):\n        pass\n'
                     'def function():\n    pass\n'
                     'def _private():\n    pass\n')
    assert public_definitions_without_docstring(tree) == ['Shown.method', 'function']
