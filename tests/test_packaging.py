"""packaging/files.txt, the spec's %files, root/ and stage.sh agree."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

TOP = Path(__file__).resolve().parent.parent
SPEC = (TOP / "packaging/claude-supervisor.spec").read_text()


def manifest() -> list[tuple[str, str, str]]:
    lines = (TOP / "packaging/files.txt").read_text().splitlines()
    rows = [line.split() for line in lines if line.strip() and not line.startswith("#")]
    return [(package, mode, path) for package, mode, path in rows]


# %files lines that stay in the section; any other % line ends it.
KEEP = ("%config", "%license", "%doc", "%dir")


def spec_files() -> dict[str, set[str]]:
    """Each package's file paths from the spec's %files sections, directories left out."""
    found: dict[str, set[str]] = {}
    package = None
    for line in SPEC.splitlines():
        header = re.match(r"%files(?:\s+(\S+))?$", line)
        if header:
            package = "claude-supervisor" + (f"-{header[1]}" if header[1] else "")
            found[package] = set()
        elif package and line.startswith("%") and not line.startswith(KEEP):
            package = None
        elif package and line.strip() and not line.startswith(("%dir", "%license", "%doc")):
            found[package].add(line.split()[-1])
    return found


def released_version() -> str:
    match = re.search(r'^version = "([^"]+)"', (TOP / "pyproject.toml").read_text(), re.M)
    assert match, "no version in pyproject.toml"
    return match[1]


def version_step() -> str:
    """The shell of packages.yml's "Read the version" step: its `run: |` block, dedented."""
    lines = (TOP / ".github/workflows/packages.yml").read_text().split("\n")
    start = lines.index("      - name: Read the version")
    run = next(i for i in range(start, len(lines)) if lines[i].strip() == "run: |")
    body = []
    for line in lines[run + 1 :]:
        if line.strip() and not line.startswith(" " * 10):
            break
        body.append(line[10:])
    return "\n".join(body)


class PackagingTest(unittest.TestCase):
    def test_every_file_in_root_is_packaged_once(self) -> None:
        shipped = sorted(path for _, _, path in manifest())
        in_tree = sorted(
            "/" + str(p.relative_to(TOP / "root"))
            for p in (TOP / "root").rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        )
        self.assertEqual(shipped, in_tree)

    def test_spec_files_match_the_manifest(self) -> None:
        expected: dict[str, set[str]] = {}
        for package, _, path in manifest():
            expected.setdefault(package, set()).add(path)
        self.assertEqual(spec_files(), expected)

    def test_every_package_has_a_debian_control_file(self) -> None:
        for package in {package for package, _, _ in manifest()}:
            control = (TOP / f"packaging/debian/{package}.control.in").read_text()
            self.assertIn(f"Package: {package}\n", control)
            self.assertIn("Version: @VERSION@-1\n", control)

    def test_conffiles_are_the_managed_settings_fragments(self) -> None:
        for package in {package for package, _, _ in manifest()}:
            conffiles = (TOP / f"packaging/debian/{package}.conffiles").read_text().split()
            expected = [p for pkg, _, p in manifest() if pkg == package and p.startswith("/etc/")]
            self.assertEqual(conffiles, expected)

    def test_stage_installs_one_package_with_its_modes(self) -> None:
        with tempfile.TemporaryDirectory() as dest:
            subprocess.run([str(TOP / "packaging/stage.sh"), "claude-supervisor-trentina", dest], check=True)
            staged = sorted("/" + str(p.relative_to(dest)) for p in Path(dest).rglob("*") if p.is_file())
            expected = sorted(p for pkg, _, p in manifest() if pkg == "claude-supervisor-trentina")
            self.assertEqual(staged, expected)
            for _, mode, path in manifest():
                installed = Path(dest) / path.lstrip("/")
                if installed.exists() and mode != "link":
                    self.assertEqual(oct(installed.stat().st_mode & 0o777)[2:], mode[1:])

    def test_links_stage_as_links(self) -> None:
        links = [path for _, mode, path in manifest() if mode == "link"]
        self.assertIn("/usr/bin/claude-agent", links)
        with tempfile.TemporaryDirectory() as dest:
            subprocess.run([str(TOP / "packaging/stage.sh"), "claude-supervisor", dest], check=True)
            for path in links:
                staged = Path(dest) / path.lstrip("/")
                self.assertTrue(staged.is_symlink(), path)
                self.assertEqual(staged.readlink(), (TOP / "root" / path.lstrip("/")).readlink())
                self.assertTrue(staged.resolve().is_file(), path)

    def test_core_package_carries_license_and_docs(self) -> None:
        with tempfile.TemporaryDirectory() as dest:
            subprocess.run([str(TOP / "packaging/stage.sh"), "claude-supervisor", dest], check=True)
            self.assertTrue((Path(dest) / "usr/share/licenses/claude-supervisor/LICENSE").is_file())
            self.assertTrue((Path(dest) / "usr/share/doc/claude-supervisor/CHANGELOG.md").is_file())
            examples = sorted(
                p.name for p in (Path(dest) / "usr/share/doc/claude-supervisor/examples").iterdir()
            )
            self.assertEqual(examples, sorted(p.name for p in (TOP / "examples").iterdir()))

    def test_released_version_has_a_changelog_entry(self) -> None:
        self.assertIn(f"## [{released_version()}]", (TOP / "CHANGELOG.md").read_text())

    def test_staged_cli_reports_the_released_version(self) -> None:
        # A release moves only pyproject.toml; 2.2.0 shipped no packages because the CLI's own
        # VERSION still said 2.1.0 (a2318). Staging stamps pyproject's into the CLI.
        with tempfile.TemporaryDirectory() as tmp:
            tree, dest = Path(tmp) / "tree", Path(tmp) / "dest"
            for name in ("packaging", "root", "examples"):
                shutil.copytree(TOP / name, tree / name, symlinks=True)
            for name in ("pyproject.toml", "LICENSE", "README.md", "CHANGELOG.md"):
                shutil.copy2(TOP / name, tree / name)
            cli = tree / "root/usr/bin/claude-supervisor"
            cli.write_text(
                re.sub(r'^VERSION = ".*"$', 'VERSION = "0.0.0"', cli.read_text(), count=1, flags=re.M)
            )
            subprocess.run([str(tree / "packaging/stage.sh"), "claude-supervisor", str(dest)], check=True)
            out = subprocess.run(
                [str(dest / "usr/bin/claude-supervisor"), "--version"],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(out.stdout.strip(), f"claude-supervisor {released_version()}")

    def run_version_step(self, event: str, ref: str) -> tuple[subprocess.CompletedProcess[str], str]:
        """Run the step as Actions would; returns the process and what it wrote to GITHUB_OUTPUT."""
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output"
            output.touch()
            env = {
                **os.environ,
                "GITHUB_EVENT_NAME": event,
                "GITHUB_REF_NAME": ref,
                "GITHUB_OUTPUT": str(output),
            }
            result = subprocess.run(
                ["bash", "-e", "-c", version_step()], cwd=TOP, env=env, capture_output=True, text=True
            )
            return result, output.read_text()

    def test_release_tag_matching_pyproject_passes(self) -> None:
        result, output = self.run_version_step("release", f"v{released_version()}")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(output, f"version={released_version()}\n")

    def test_release_tag_not_matching_pyproject_fails(self) -> None:
        result, output = self.run_version_step("release", "v0.0.0")
        self.assertEqual(result.returncode, 1)
        self.assertIn("does not match pyproject.toml version", result.stdout)
        self.assertEqual(output, "")

    def test_push_needs_no_tag(self) -> None:
        result, output = self.run_version_step("push", "main")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(output, f"version={released_version()}\n")


if __name__ == "__main__":
    unittest.main()
