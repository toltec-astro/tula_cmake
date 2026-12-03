"""TolTEC override of Ceres Solver that uses only the spec's libraries."""

from spack.package import depends_on
from spack_repo.builtin.packages.ceres_solver.package import (
    CeresSolver as BuiltinCeresSolver,
)


class CeresSolver(BuiltinCeresSolver):
    """Builtin recipe that passes its LAPACK and BLAS libraries to CMake.

    Without them, CMake also searches the host and takes FlexiBLAS before
    OpenBLAS. The recipe has no METIS dependency, so it builds without METIS.
    """

    depends_on("blas")

    def cmake_args(self) -> list[str]:
        """Add the LAPACK and BLAS libraries of the spec; disable METIS."""
        blas = self.spec["blas"].libs
        args = [
            *super().cmake_args(),
            self.define("LAPACK_LIBRARIES", self.spec["lapack"].libs + blas),
            self.define("BLAS_LIBRARIES", blas),
        ]
        if self.spec.satisfies("@2.2:"):
            args.append(self.define("EIGENMETIS", False))
        return args
