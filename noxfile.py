#!/usr/bin/env -S uv run --script

# /// script
# dependencies = ["nox>=2025.2.9"]
# ///

from __future__ import annotations

import nox

nox.needs_version = ">=2025.2.9"
nox.options.default_venv_backend = "uv|virtualenv"


@nox.session(reuse_venv=True)
def lint(session: nox.Session) -> None:
    """
    Run the linter.
    """
    session.install("prek")
    session.run("prek", "run", "--all-files", *session.posargs)


@nox.session
def pylint(session: nox.Session) -> None:
    """
    Run pylint.
    """

    session.install("-e.[image]", "pylint")
    session.run("pylint", "uproot_browser", *session.posargs)


@nox.session
def tests(session: nox.Session) -> None:
    """
    Run the unit and regular tests.
    """
    session.install("-e.", "--group=test")
    session.run("pytest", *session.posargs)


@nox.session(name="tests-image")
def tests_image(session: nox.Session) -> None:
    """
    Run the tests with the [image] extra.
    """
    session.install("-e.[image]", "--group=test")
    session.run("pytest", *session.posargs)


@nox.session(name="tests-pelicanfs")
def tests_pelicanfs(session: nox.Session) -> None:
    """
    Run the tests that need pelicanfs (the login modal, not on Windows).
    """
    session.install("-e.", "--group=test", "pelicanfs>=2")
    session.run("pytest", "tests/test_pelicanfs.py", *session.posargs)


@nox.session(venv_backend="uv")
def minimums(session: nox.Session) -> None:
    """
    Run the unit and regular tests.
    """
    session.install(
        "-e.",
        "--group=test",
        "--resolution=lowest-direct",
        "--only-binary=:all:",
        "--no-binary=uproot_browser",
    )
    session.run("pytest", *session.posargs)


@nox.session(default=False)
def run(session: nox.Session) -> None:
    """
    Install and run.
    """
    session.install("-e.", "--compile")
    session.run("uproot-browser", *session.posargs)


@nox.session(reuse_venv=True, default=False)
def build(session: nox.Session) -> None:
    """
    Build an SDist and wheel.
    """

    session.install("build")
    session.run("python", "-m", "build")


@nox.session(default=False)
def make_logo(session: nox.Session) -> None:
    """
    Rerender the logo.
    """

    session.install("pillow")
    session.run("python", "docs/make_logo.py")


if __name__ == "__main__":
    nox.main()
