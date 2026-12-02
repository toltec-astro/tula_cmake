"""TolTEC override of glog that does not use a host libunwind."""

from spack_repo.builtin.packages.glog.package import Glog as BuiltinGlog


class Glog(BuiltinGlog):
    """Builtin recipe that does not search for libunwind.

    The recipe has no libunwind dependency, so CMake can only find the host's.
    """

    def cmake_args(self) -> list[str]:
        """Skip the search for libunwind."""
        return [
            *super().cmake_args(),
            self.define("CMAKE_DISABLE_FIND_PACKAGE_Unwind", True),
        ]
