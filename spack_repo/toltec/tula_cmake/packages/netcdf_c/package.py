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
    """Builtin CMake builder that does not use host libxml2 or filter libraries."""

    def cmake_args(self) -> list[str]:
        """Use libxml2 and the filter libraries only with their variants.

        The builtin Autotools builder does the same. Without a variant, the
        recipe has no dependency, so CMake can only find the host's library.
        """
        args = super().cmake_args()
        if self.spec.satisfies("@4.9.0:"):
            prefix = "NETCDF_" if self.spec.satisfies("@4.9.3:") else ""
            args.append(self.define_from_variant(f"{prefix}ENABLE_LIBXML2", "dap"))
            for variant in ("szip", "zstd", "blosc"):
                if self.spec.satisfies(f"~{variant}"):
                    name = variant.capitalize()  # Szip, Zstd, Blosc
                    args.append(self.define(f"CMAKE_DISABLE_FIND_PACKAGE_{name}", True))
        return args
