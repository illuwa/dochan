"""Build the optional native accelerators (C, plus one Rust extension) only when explicitly requested."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

from setuptools import Extension, setup
from setuptools.command.build_ext import build_ext
from setuptools.errors import ExecError


class RustExtension(Extension):
    """A cdylib built by cargo and installed as a CPython abi3 extension module."""

    def __init__(self, name, manifest, library):
        super().__init__(name, [], optional=True, py_limited_api=True)
        self.manifest = manifest
        self.library = library


def _cargo():
    cargo = shutil.which("cargo")
    if cargo is None:
        cargo = shutil.which("cargo", path=str(Path.home() / ".cargo" / "bin"))
    return cargo


class AcceleratorBuildExt(build_ext):
    def build_extension(self, ext):
        if not isinstance(ext, RustExtension):
            return super().build_extension(ext)
        cargo = _cargo()
        if cargo is None:
            raise ExecError("cargo not found; dochan falls back to the Python XLS parser")
        environment = dict(os.environ, PYO3_PYTHON=sys.executable,
                           CARGO_TARGET_DIR=str(Path(self.build_temp).resolve() / "rust-target"))
        # Keep the macOS deployment floor equal to the wheel tag (see the CI host_platform pins).
        platform = os.environ.get("_PYTHON_HOST_PLATFORM", "")
        if platform.startswith("macosx-") and "MACOSX_DEPLOYMENT_TARGET" not in environment:
            environment["MACOSX_DEPLOYMENT_TARGET"] = platform.split("-")[1]
        try:
            # nosemgrep: dangerous-subprocess-use-audit, dangerous-subprocess-use-tainted-env-args
            subprocess.run([cargo, "build", "--locked", "--release", "--manifest-path", ext.manifest],
                           check=True, env=environment)
        except subprocess.CalledProcessError as error:
            # Optional like the C modules; the release wheel check fails if it is missing.
            raise ExecError(f"cargo build failed with exit status {error.returncode}") from error
        suffix = {"win32": ".dll", "darwin": ".dylib"}.get(sys.platform, ".so")
        prefix = "" if sys.platform == "win32" else "lib"
        built = Path(environment["CARGO_TARGET_DIR"]) / "release" / f"{prefix}{ext.library}{suffix}"
        target = Path(self.get_ext_fullpath(ext.name))
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(built, target)

    def build_extensions(self):
        # The interpreter and line assembly must reproduce Python's float results bit for bit,
        # so the compiler may not fuse a multiply and an add. Select by the actual compiler:
        # MinGW on Windows still takes GCC flags.
        flags = ["/fp:precise"] if self.compiler.compiler_type == "msvc" else ["-ffp-contract=off"]
        for extension in self.extensions:
            extension.extra_compile_args = list(extension.extra_compile_args or []) + flags
        super().build_extensions()


def _extension(name, sources, depends=()):
    return Extension(
        name, sources, depends=list(depends),
        optional=True, py_limited_api=True,
        define_macros=[("Py_LIMITED_API", "0x03090000")],
    )


extensions = []
if os.environ.get("DOCHAN_BUILD_ACCEL") == "1":
    extensions = [
        _extension("dochan.output._cjson", ["dochan/output/_cjson.c"]),
        _extension("dochan.utils._caes", ["dochan/utils/_caes.c"]),
        _extension("dochan.utils._cdes", ["dochan/utils/_cdes.c"]),
        _extension("dochan.pdf._cnotes", ["dochan/pdf/_cnotes.c"]),
        _extension("dochan.pdf._cheadings", ["dochan/pdf/_cheadings.c"]),
        _extension("dochan.pdf._clayout", ["dochan/pdf/_clayout.c"]),
        _extension("dochan.pdf._cbody", ["dochan/pdf/_cbody.c"]),
        _extension("dochan.utils._cxml", ["dochan/utils/_cxml.c"]),
        _extension("dochan.pdf._cscan", ["dochan/pdf/_cscan.c"]),
        _extension("dochan.pdf._cinterp", ["dochan/pdf/_cinterp.c"],
                   depends=["dochan/pdf/_cinterp_objects.h", "dochan/pdf/_cinterp_paths.h",
                            "dochan/pdf/_cinterp_show.h", "dochan/pdf/_cinterp_profile.h",
                            "dochan/pdf/_csegments.h", "dochan/pdf/_cinterp_segments.h",
                            "dochan/pdf/_cinterp_marked.h"]),
        _extension("dochan.pdf._ccmap", ["dochan/pdf/_ccmap.c"]),
        _extension("dochan.pdf._cobjects", ["dochan/pdf/_cobjects.c"],
                   depends=["dochan/pdf/_cinterp_profile.h"]),
        _extension("dochan.pdf._clines", ["dochan/pdf/_clines.c"],
                   depends=["dochan/pdf/_cinterp_profile.h"]),
        _extension("dochan.pdf._ctables", ["dochan/pdf/_ctables.c"],
                   depends=["dochan/pdf/_ctables_geometry.h", "dochan/pdf/_ctables_text.h",
                            "dochan/pdf/_clayout.c", "dochan/pdf/_csegments.h"]),
        # Rust (pyo3, abi3-py39): large XLS sheet cell records; the Python parser is the fallback.
        RustExtension("dochan.office_binary._xls_sheet_rust",
                      "rust/xls-sheet/Cargo.toml", "_xls_sheet_rust"),
    ]

setup(
    ext_modules=extensions,
    cmdclass={"build_ext": AcceleratorBuildExt} if extensions else {},
    # The sdist carries the build source; wheels carry executable packages.
    exclude_package_data={"dochan.output": ["_cjson.c"], "dochan.utils": ["_cxml.c", "_caes.c", "_cdes.c"], "dochan.pdf": ["_cscan.c", "_cinterp.c", "_cinterp_objects.h",
                                         "_cinterp_paths.h", "_cinterp_show.h", "_cinterp_profile.h",
                                         "_csegments.h", "_cinterp_segments.h", "_cinterp_marked.h",
                                         "_clines.c", "_cobjects.c", "_ccmap.c",
                                         "_cnotes.c", "_cheadings.c", "_cbody.c", "_clayout.c",
                                         "_ctables.c", "_ctables_geometry.h", "_ctables_text.h"]},
    options={"bdist_wheel": {"py_limited_api": "cp39"}} if extensions else {},
)
