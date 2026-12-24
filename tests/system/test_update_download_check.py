"""update.sh stops before any change if it needs downloads that cannot be made."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
CHECK = ROOT / 'scripts' / 'download_check.sh'


def run_check(*, installed, apt_update_works, pip_satisfied, pypi_reachable):
    """Source download_check.sh with stand-ins for dpkg-query, apt-get and python."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        bin_dir = tmp / 'bin'
        bin_dir.mkdir()
        calls = tmp / 'calls'

        def program(name, body):
            path = bin_dir / name
            path.write_text('#!/bin/bash\necho "' + name + ' $*" >> "' + str(calls) + '"\n'
                            + body + '\n', encoding='utf-8')
            path.chmod(0o755)

        installed_list = ' '.join(installed)
        program('dpkg-query', 'for p in ' + installed_list + '; do [[ "${@: -1}" == "$p" ]] '
                '&& { echo "install ok installed"; exit 0; }; done; exit 1')
        program('apt-get', 'exit ' + ('0' if apt_update_works else '100'))
        program('fakepython', '\n'.join((
            'case "$*" in',
            '  *"pip install"*) exit ' + ('0' if pip_satisfied else '1') + ' ;;',
            '  *socket*) exit ' + ('0' if pypi_reachable else '1') + ' ;;',
            'esac', 'exit 2')))
        packages = tmp / 'packages.lst'
        packages.write_text('# comment\ncdparanoia\npython3-pil  # inline\n\n', encoding='utf-8')
        requirements = tmp / 'requirements.txt'
        requirements.write_text('soco\n', encoding='utf-8')
        script = (f'fail() {{ echo "FAIL: $*" >&2; exit 1; }}\n'
                  f'source "{CHECK}"\n'
                  f'check_downloads_possible "{packages}" "{requirements}" "{bin_dir}/fakepython"\n'
                  'echo CHECK-OK\n')
        result = subprocess.run(['bash', '-c', script], capture_output=True, text=True,
                                env={**os.environ, 'PATH': f'{bin_dir}:{os.environ["PATH"]}'})
        made = calls.read_text(encoding='utf-8') if calls.exists() else ''
        return result, made


class DownloadCheckTests(unittest.TestCase):
    def test_nothing_to_download_needs_no_internet(self):
        result, calls = run_check(installed=('cdparanoia', 'python3-pil'), apt_update_works=False,
                                  pip_satisfied=True, pypi_reachable=False)
        self.assertIn('CHECK-OK', result.stdout)
        self.assertNotIn('apt-get', calls)

    def test_missing_package_without_package_sources_stops_with_a_clear_message(self):
        result, _calls = run_check(installed=('cdparanoia',), apt_update_works=False,
                                   pip_satisfied=True, pypi_reachable=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn('python3-pil', result.stderr)
        self.assertIn('nothing has been changed', result.stderr)
        self.assertNotIn('CHECK-OK', result.stdout)

    def test_python_packages_without_pypi_stop_with_a_clear_message(self):
        result, _calls = run_check(installed=('cdparanoia', 'python3-pil'), apt_update_works=True,
                                   pip_satisfied=False, pypi_reachable=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn('pypi.org', result.stderr)

    def test_downloads_that_are_possible_pass(self):
        result, calls = run_check(installed=(), apt_update_works=True,
                                  pip_satisfied=False, pypi_reachable=True)
        self.assertIn('CHECK-OK', result.stdout)
        self.assertIn('apt-get update', calls)


class UpdateScriptUsesTheCheckTests(unittest.TestCase):
    def test_check_runs_before_the_program_is_replaced_and_before_packages(self):
        script = (ROOT / 'scripts' / 'update.sh').read_text(encoding='utf-8')
        check = 'check_downloads_possible "$ROOT/scripts/packages.lst"'
        replace = 'install_program.py" --source "$ROOT" --update --apply'
        self.assertLess(script.index(check), script.index(replace))
        self.assertLess(script.rindex(check), script.index("section 'Packages'"))
        self.assertIn('source "$ROOT/scripts/download_check.sh"', script)


if __name__ == '__main__':
    unittest.main()
