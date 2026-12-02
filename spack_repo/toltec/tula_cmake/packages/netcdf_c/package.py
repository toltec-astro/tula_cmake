"""TolTEC override of NetCDF C that uses only Spack's libraries."""

from spack.package import filter_file
from spack_repo.builtin.packages.netcdf_c.package import (
    AutotoolsBuilder,  # noqa: F401  Spack looks up the builders in this module.
    CMakeBuilder as BuiltinCMakeBuilder,
    NetcdfC as BuiltinNetcdfC,
)


class NetcdfC(BuiltinNetcdfC):
    """Builtin recipe with complete install RPATHs."""

    def patch(self) -> None:
        """Keep the dependencies in the RPATH of ``ncgen``, as in the other tools."""
        filter_file(
            r"^(SET|set)\(CMAKE_INSTALL_RPATH_USE_LINK_PATH FALSE\)",
            "",
            "ncgen/CMakeLists.txt",
        )


class CMakeBuilder(BuiltinCMakeBuilder):
    """Builtin CMake builder that does not use a host libxml2."""

    def cmake_args(self) -> list[str]:
        """Use libxml2 only with DAP, as the builtin Autotools builder does."""
        args = super().cmake_args()
        if self.spec.satisfies("@4.9.0:"):
            prefix = "NETCDF_" if self.spec.satisfies("@4.9.3:") else ""
            args.append(self.define_from_variant(f"{prefix}ENABLE_LIBXML2", "dap"))
        return args
