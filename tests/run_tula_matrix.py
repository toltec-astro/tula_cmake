"""Run the Tula component gate: each case's closure, package tests and consumers.

Tula's ``tests/components.yaml`` declares the components, their requirements,
the packages each adds, and the gate cases. For each case and compiler lane
this runner writes a Spack environment with the case's ``tula`` root, checks
the concrete graph against the declared closure, installs it with tests,
builds and runs the case's installed consumers, and checks that requesting a
component outside the closure fails ``find_package``.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import yaml

COMPILERS = {"gcc14": "gcc@14.2.0", "llvm20": "llvm@20.1.2"}

# The shared configuration scopes every gate environment includes.
CONFIG_SCOPES = (
    "environments/acceptance/config/repos.yaml",
    "environments/acceptance/config/stage.yaml",
    "environments/acceptance/config/devcontainer/packages.yaml",
)

# TulaCMake's adapter-only consumer finds these adapters without Tula; it runs
# in every case whose closure contains all of them.
ADAPTER_CONSUMER = "tests/deps_consumer"
ADAPTER_CONSUMER_PACKAGES = frozenset(
    {"tula-logging", "tula-yaml-cpp", "tula-csv-parser", "tula-eigen3"}
)


class GateError(RuntimeError):
    """A gate check failed."""


@dataclass(frozen=True)
class Case:
    """One gate case: a ``tula`` root and its consumers."""

    name: str
    components: tuple[str, ...]
    openmp: bool
    consumers: tuple[str, ...]
    cache: dict[str, str]


@dataclass(frozen=True)
class ComponentTable:
    """Tula's components, their requirements and packages, and the cases."""

    requires: dict[str, tuple[str, ...]]
    packages: dict[str, tuple[str, ...]]
    cases: dict[str, Case]

    @classmethod
    def read(cls, path: Path) -> ComponentTable:
        document = yaml.safe_load(path.read_text())
        components = document["components"]
        requires = {k: tuple(v["requires"]) for k, v in components.items()}
        packages = {k: tuple(v["packages"]) for k, v in components.items()}
        cases = {
            name: Case(
                name=name,
                components=tuple(item["components"]),
                openmp=bool(item.get("openmp", False)),
                consumers=tuple(item["consumers"]),
                cache={k: str(v) for k, v in item.get("cache", {}).items()},
            )
            for name, item in document["cases"].items()
        }
        for case in cases.values():
            unknown = set(case.components) - set(requires)
            if unknown:
                raise GateError(f"case {case.name}: unknown {sorted(unknown)}")
        return cls(requires=requires, packages=packages, cases=cases)

    def closure(self, components: tuple[str, ...]) -> set[str]:
        """Return the components and everything they require, with core."""
        result = {"core"}
        pending = list(components)
        while pending:
            component = pending.pop()
            if component not in result:
                result.add(component)
                pending.extend(self.requires[component])
        return result

    @property
    def variants(self) -> list[str]:
        """Component names that are ``tula`` variants (all but core)."""
        return [c for c in self.requires if c != "core"]


class Gate:
    """Run cases against one TulaCMake and one Tula checkout."""

    def __init__(self, spack: str, root: Path, tula: Path, build: Path):
        self.spack = spack
        self.root = root
        self.tula = tula
        self.build = build
        self.table = ComponentTable.read(tula / "tests/components.yaml")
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
        closure = self.table.closure(case.components)
        packages = {"tula-cmake", "tula"}
        for component in closure:
            packages.update(self.table.packages[component])
        variants = "".join(f"+{c}" for c in case.components)
        if case.openmp:
            variants += "+openmp"
        tula_version = self.develop["tula"]["spec"].split("@", 1)[1]
        manifest = {
            "spack": {
                "include": [str(self.root / scope) for scope in CONFIG_SCOPES],
                "specs": [f"tula@{tula_version}{variants} %cxx={COMPILERS[compiler]}"],
                "concretizer": {"unify": True, "reuse": False},
                "view": {"default": {"root": ".spack-view", "link": "roots"}},
                "develop": {
                    name: entry
                    for name, entry in self.develop.items()
                    if name in packages
                },
                "packages": {"cxx": {"require": COMPILERS[compiler]}},
            }
        }
        environment = self.build / case.name / compiler
        environment.mkdir(parents=True, exist_ok=True)
        (environment / "spack.yaml").write_text(
            yaml.safe_dump(manifest, sort_keys=False)
        )
        return environment

    def check_graph(self, case: Case, environment: Path) -> set[str]:
        """Check the concrete graph against the declared closure.

        Returns the package names reachable from the ``tula`` root.
        """
        lock = json.loads((environment / "spack.lock").read_text())
        specs = lock["concrete_specs"]
        (root,) = lock["roots"]
        names: set[str] = set()
        pending = [root["hash"]]
        seen: set[str] = set()
        while pending:
            dag_hash = pending.pop()
            if dag_hash in seen:
                continue
            seen.add(dag_hash)
            node = specs[dag_hash]
            names.add(node["name"])
            pending.extend(d["hash"] for d in node.get("dependencies", []))

        tula_node = specs[root["hash"]]
        parameters = tula_node["parameters"]
        closure = self.table.closure(case.components)
        errors = []
        for component in self.table.variants:
            expected = component in closure
            if parameters.get(component) is not expected:
                errors.append(f"tula variant {component}={parameters.get(component)}")
        if parameters.get("openmp") is not case.openmp:
            errors.append(f"tula variant openmp={parameters.get('openmp')}")
        for component, component_packages in self.table.packages.items():
            for package in component_packages:
                present = package in names
                if present and component not in closure:
                    errors.append(f"unexpected {package} (component {component})")
                if component in closure and not present:
                    errors.append(f"missing {package} (component {component})")
        if errors:
            raise GateError(f"case {case.name}: " + "; ".join(errors))
        print(f"closure {sorted(closure)}: graph matches", flush=True)
        return names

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

    def check_missing_component(
        self, case: Case, environment: Path, prefix: str, compiler: str
    ) -> None:
        """Requesting a component outside the closure fails ``find_package``."""
        closure = self.table.closure(case.components)
        missing = next(c for c in self.table.variants if c not in closure)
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
                f"case {case.name}: configuring with {missing} failed for "
                "another reason"
            )
        print(f"missing component {missing}: find_package fails", flush=True)

    def run_case(self, case: Case, compiler: str) -> None:
        environment = self.write_environment(case, compiler)
        self._spack(environment, "concretize", "--force")
        names = self.check_graph(case, environment)
        # Develop specs keep a stable DAG hash while their source changes.
        # Overwrite ensures the gate exercises the current checkout.
        self._spack(
            environment, "install", "--yes-to-all", "--test=all",
            "--overwrite", "--show-log-on-error",
        )  # fmt: skip
        prefix = self._spack(environment, "location", "-i", "tula").stdout.strip()
        consumers = self.build / "consumers" / case.name / compiler
        for consumer in case.consumers:
            self.build_consumer(
                environment,
                self.tula / consumer,
                consumers / Path(consumer).name,
                prefix,
                case.cache,
            )
        if ADAPTER_CONSUMER_PACKAGES <= names:
            self.build_consumer(
                environment,
                self.root / ADAPTER_CONSUMER,
                consumers / Path(ADAPTER_CONSUMER).name,
                prefix,
                {},
            )
        self.check_missing_component(case, environment, prefix, compiler)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spack", default="spack")
    parser.add_argument("--root", type=Path, required=True, help="TulaCMake checkout")
    parser.add_argument("--tula", type=Path, required=True, help="Tula checkout")
    parser.add_argument("--build", type=Path, required=True, help="output directory")
    parser.add_argument("--case", default="all")
    parser.add_argument("--compiler", default="all", choices=["all", *COMPILERS])
    args = parser.parse_args()

    gate = Gate(args.spack, args.root.resolve(), args.tula.resolve(), args.build)
    cases = (
        list(gate.table.cases.values())
        if args.case == "all"
        else [gate.table.cases[args.case]]
    )
    compilers = list(COMPILERS) if args.compiler == "all" else [args.compiler]
    for case in cases:
        for compiler in compilers:
            start = time.monotonic()
            print(f"=== case {case.name} {compiler}", flush=True)
            gate.run_case(case, compiler)
            print(
                f"=== case {case.name} {compiler} passed "
                f"in {time.monotonic() - start:.0f}s",
                flush=True,
            )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except GateError as error:
        print(f"tula-matrix: {error}", file=sys.stderr)
        sys.exit(1)
