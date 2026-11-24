"""Run the Tula component gate: one installed ``tula`` root per component.

The cases come from Tula itself: each component variant of the ``tula``
recipe has an installed consumer ``tests/<component>_consumer/``, and ``core``
has ``tests/core_consumer/``. For each case and compiler lane the runner
writes a Spack environment with the root ``tula+<component>``, installs it
with tests, builds and runs the consumer, and checks that requesting a
component the install lacks fails ``find_package``. A closure that enables
``perflibs`` runs with OpenMP on and off. The ``core`` case, which runs first
in each lane, checks that a core-only ``tula`` has no library dependency.

The recipe and Tula's CMake each state the component requirements; the gate
compares them and repeats neither. A requirement missing from the recipe fails
the case's CMake configuration. A requirement only the recipe states enables
more components than the closure Tula's CMake records in the installed
``tulaComponents.json``, and the case fails.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import yaml

COMPILERS = {"gcc14": "gcc@14.2.0", "llvm20": "llvm@20.1.2"}

# The shared configuration scopes every gate environment includes.
CONFIG_SCOPES = (
    "environments/acceptance/config/repos.yaml",
    "environments/acceptance/config/stage.yaml",
    "environments/acceptance/config/devcontainer/packages.yaml",
)

# Boolean ``tula`` variants that are not components: the CMake build-system
# option and the OpenMP capability of perflibs.
NON_COMPONENT_VARIANTS = frozenset({"ipo", "openmp"})

# TulaCMake's adapter-only consumer finds these adapters without Tula; it runs
# in every case whose graph contains all of them.
ADAPTER_CONSUMER = "tests/deps_consumer"
ADAPTER_CONSUMER_PACKAGES = frozenset(
    {"tula-logging", "tula-yaml-cpp", "tula-csv-parser", "tula-eigen3"}
)


class GateError(RuntimeError):
    """A gate check failed."""


@dataclass(frozen=True)
class Case:
    """One installed ``tula`` root and its consumer."""

    component: str
    openmp: bool = False
    cache: dict[str, str] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return f"{self.component}_openmp" if self.openmp else self.component

    @property
    def variants(self) -> str:
        result = "" if self.component == "core" else f"+{self.component}"
        return result + ("+openmp" if self.openmp else "")


@dataclass(frozen=True)
class Graph:
    """The concrete graph of an environment's ``tula`` root."""

    variants: dict[str, bool]
    names: frozenset[str]
    library_dependencies: frozenset[str]

    @classmethod
    def read(cls, environment: Path) -> Graph:
        lock = json.loads((environment / "spack.lock").read_text())
        specs = lock["concrete_specs"]
        (root,) = lock["roots"]
        names: set[str] = set()
        pending = [root["hash"]]
        seen: set[str] = set()
        while pending:
            dag_hash = pending.pop()
            if dag_hash not in seen:
                seen.add(dag_hash)
                names.add(specs[dag_hash]["name"])
                pending.extend(
                    d["hash"] for d in specs[dag_hash].get("dependencies", [])
                )
        node = specs[root["hash"]]
        # Recipe library edges are ("build", "link"); Spack's compiler
        # runtime edges are link only.
        libraries = {
            d["name"]
            for d in node.get("dependencies", [])
            if {"build", "link"} <= set(d["parameters"]["deptypes"])
        }
        variants = {k: v for k, v in node["parameters"].items() if isinstance(v, bool)}
        return cls(variants, frozenset(names), frozenset(libraries))

    @property
    def components_off(self) -> list[str]:
        """Component variants that are off, in name order."""
        return sorted(
            k
            for k, v in self.variants.items()
            if not v and k not in NON_COMPONENT_VARIANTS
        )


class Gate:
    """Run cases against one TulaCMake and one Tula checkout."""

    def __init__(self, spack: str, root: Path, tula: Path, build: Path):
        self.spack = spack
        self.root = root
        self.tula = tula
        self.build = build
        self.develop = {}
        for repository in (root, tula):
            document = yaml.safe_load(
                (repository / "spack_repo/develop.yaml").read_text()
            )
            for name, entry in document["develop"].items():
                self.develop[name] = {
                    "spec": entry["spec"],
                    "path": str((repository / entry["path"]).resolve()),
                }

    def consumer(self, component: str) -> Path:
        return self.tula / "tests" / f"{component}_consumer"

    def components(self, core: Graph) -> list[str]:
        """Return the component variants, checking each has a consumer."""
        components = sorted(k for k in core.variants if k not in NON_COMPONENT_VARIANTS)
        missing = [c for c in ["core", *components] if not self.consumer(c).is_dir()]
        if missing:
            raise GateError(f"components without tests/<component>_consumer: {missing}")
        return components

    def _run(self, *args: str, check: bool = True) -> subprocess.CompletedProcess:
        print("+", " ".join(args), flush=True)
        result = subprocess.run(args, text=True, capture_output=True, check=False)
        sys.stdout.write(result.stdout)
        sys.stderr.write(result.stderr)
        if check and result.returncode != 0:
            raise GateError(f"command failed ({result.returncode}): {args[:4]}")
        return result

    def _spack(self, environment: Path, *args: str, **kwargs):
        return self._run(self.spack, "-e", str(environment), *args, **kwargs)

    def write_environment(self, case: Case, compiler: str) -> Path:
        """Write the case's environment and return its directory."""
        tula_version = self.develop["tula"]["spec"].split("@", 1)[1]
        manifest = {
            "spack": {
                "include": [str(self.root / scope) for scope in CONFIG_SCOPES],
                "specs": [
                    f"tula@{tula_version}{case.variants} %cxx={COMPILERS[compiler]}"
                ],
                "concretizer": {"unify": True, "reuse": False},
                "view": {"default": {"root": ".spack-view", "link": "roots"}},
                "develop": self.develop,
                "packages": {"cxx": {"require": COMPILERS[compiler]}},
            }
        }
        environment = self.build / case.name / compiler
        environment.mkdir(parents=True, exist_ok=True)
        (environment / "spack.yaml").write_text(
            yaml.safe_dump(manifest, sort_keys=False)
        )
        return environment

    def concretize(self, case: Case, compiler: str) -> tuple[Path, Graph]:
        """Concretize the case; a core-only root must have no library edge."""
        environment = self.write_environment(case, compiler)
        self._spack(environment, "concretize", "--force")
        graph = Graph.read(environment)
        if case.component == "core" and graph.library_dependencies:
            libraries = sorted(graph.library_dependencies)
            raise GateError(f"core-only tula has library dependencies: {libraries}")
        return environment, graph

    def build_consumer(
        self,
        environment: Path,
        source: Path,
        build: Path,
        prefix: str,
        cache: dict[str, str],
    ) -> None:
        defines = [f"-D{k}={v}" for k, v in cache.items()]
        configure = [
            "cmake", "--fresh", "-S", str(source), "-B", str(build),
            "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
            f"-DCMAKE_PREFIX_PATH={prefix}", *defines,
        ]  # fmt: skip
        self._spack(environment, "build-env", "tula", "--", *configure)
        self._spack(
            environment, "build-env", "tula", "--",
            "cmake", "--build", str(build), "--parallel",
        )  # fmt: skip
        self._spack(
            environment, "build-env", "tula", "--",
            "ctest", "--test-dir", str(build), "--output-on-failure",
        )  # fmt: skip

    def check_requirements(self, case: Case, graph: Graph, prefix: str) -> None:
        """Spack enables exactly the closure Tula's CMake records."""
        (path,) = Path(prefix).glob("*/cmake/tula/tulaComponents.json")
        recorded: dict[str, list[str]] = json.loads(path.read_text())
        closure: set[str] = set()
        pending = [] if case.component == "core" else [case.component]
        while pending:
            component = pending.pop()
            if component not in closure:
                closure.add(component)
                pending.extend(recorded.get(component, []))
        enabled = {
            k
            for k, v in graph.variants.items()
            if v and k not in NON_COMPONENT_VARIANTS
        }
        if enabled != closure or set(recorded) != enabled:
            raise GateError(
                f"case {case.name}: Spack enables {sorted(enabled)}; "
                f"Tula's CMake requires {sorted(closure)} "
                f"and records {sorted(recorded)}"
            )
        print(f"requirements {sorted(closure)}: recipe and CMake agree", flush=True)

    def check_missing_component(
        self, case: Case, graph: Graph, environment: Path, prefix: str, compiler: str
    ) -> None:
        """Requesting a component the install lacks fails ``find_package``."""
        missing = graph.components_off[0]
        build = self.build / "consumers" / case.name / compiler / "missing"
        result = self._spack(
            environment, "build-env", "tula", "--",
            "cmake", "--fresh",
            "-S", str(self.tula / "tests/missing_component"),
            "-B", str(build), "-G", "Ninja",
            f"-DCMAKE_PREFIX_PATH={prefix}",
            f"-DTULA_MISSING_COMPONENT={missing}",
            check=False,
        )  # fmt: skip
        if result.returncode == 0:
            raise GateError(f"case {case.name}: find_package accepted {missing}")
        if "tula_FOUND to FALSE" not in result.stdout + result.stderr:
            raise GateError(
                f"case {case.name}: configuring with {missing} failed for another reason"
            )
        print(f"missing component {missing}: find_package fails", flush=True)

    def run_case(
        self, case: Case, compiler: str, environment: Path, graph: Graph
    ) -> None:
        start = time.monotonic()
        print(f"=== case {case.name} {compiler}", flush=True)
        # Develop specs keep a stable DAG hash while their source changes.
        # Overwrite ensures the gate exercises the current checkout.
        self._spack(
            environment, "install", "--yes-to-all", "--test=all",
            "--overwrite", "--show-log-on-error",
        )  # fmt: skip
        prefix = self._spack(environment, "location", "-i", "tula").stdout.strip()
        self.check_requirements(case, graph, prefix)
        consumers = self.build / "consumers" / case.name / compiler
        self.build_consumer(
            environment,
            self.consumer(case.component),
            consumers / f"{case.component}_consumer",
            prefix,
            case.cache,
        )
        if ADAPTER_CONSUMER_PACKAGES <= graph.names:
            self.build_consumer(
                environment,
                self.root / ADAPTER_CONSUMER,
                consumers / Path(ADAPTER_CONSUMER).name,
                prefix,
                {},
            )
        self.check_missing_component(case, graph, environment, prefix, compiler)
        elapsed = time.monotonic() - start
        print(f"=== case {case.name} {compiler} passed in {elapsed:.0f}s", flush=True)

    def run_component(self, component: str, compiler: str) -> Graph:
        """Run a component's case; where perflibs is on, with OpenMP off and on."""
        environment, graph = self.concretize(Case(component), compiler)
        if not graph.variants.get("perflibs"):
            self.run_case(Case(component), compiler, environment, graph)
            return graph
        no_openmp = Case(component, cache={"EXPECT_OPENMP": "0"})
        self.run_case(no_openmp, compiler, environment, graph)
        openmp = Case(component, openmp=True, cache={"EXPECT_OPENMP": "1"})
        self.run_case(openmp, compiler, *self.concretize(openmp, compiler))
        return graph


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spack", default="spack")
    parser.add_argument("--root", type=Path, required=True, help="TulaCMake checkout")
    parser.add_argument("--tula", type=Path, required=True, help="Tula checkout")
    parser.add_argument("--build", type=Path, required=True, help="output directory")
    parser.add_argument("--case", default="all", help="component name, or all")
    parser.add_argument("--compiler", default="all", choices=["all", *COMPILERS])
    args = parser.parse_args()

    gate = Gate(args.spack, args.root.resolve(), args.tula.resolve(), args.build)
    compilers = list(COMPILERS) if args.compiler == "all" else [args.compiler]
    for compiler in compilers:
        components = gate.components(gate.run_component("core", compiler))
        if args.case not in ["all", "core", *components]:
            raise GateError(f"unknown component {args.case}; known: {components}")
        for component in components:
            if args.case in ("all", component):
                gate.run_component(component, compiler)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except GateError as error:
        print(f"tula-matrix: {error}", file=sys.stderr)
        sys.exit(1)
