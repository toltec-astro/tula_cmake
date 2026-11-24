# Acceptance gates

Run the gates before a change to TulaCMake, Tula, Kidscpp or Citlali lands.
Each gate is a `just` recipe that runs Spack and CMake commands; each verifies
one part of the specification (`design/spec.md`).

## Prerequisites

- The development container (`cpp/.devcontainer`): Ubuntu 24.04 with GCC 14,
  LLVM 20, CMake, Ninja, `just` and Spack 1.2.2.
- The sibling checkouts in one folder:

  ```text
  /workspaces/cpp/
  ├── tula_cmake/
  ├── tula/
  ├── kidscpp/
  ├── citlali/
  └── tolteca_test_data/   real-data fixtures (acceptance-matrix, citlali-real-workdir)
  ```

`just unit` needs only CMake. The other gates need Spack.

## Gates

| Gate | Verifies | Spec section |
| --- | --- | --- |
| `just unit` | TulaCMake installs; a fixture producer and a separate consumer use the installed functions; every repository-owned Spack include resolves | CMake conventions |
| `just spack-matrix` | Two vertical-slice environments constrain direct and transitive variants from the root | Spack recipes |
| `just tula-matrix` | Each Tula component alone (`tula+<component>`, with OpenMP on and off where `perflibs` is enabled): package tests, its installed consumer, a missing component fails `find_package`; a core-only Tula has no library dependency; the adapter-only consumer where the graph has its adapters | Acceptance gates |
| `just tula-ccfits-matrix` | `tula_deps::ccfits` with system and Spack-built CCfits and CFITSIO | Dependency adapters |
| `just acceptance-matrix` | Tula, Kidscpp and Citlali package tests, their required real-data tests, installed consumers and the installed CLI | Acceptance gates |
| `just snapshot-matrix` | The chain from immutable commits, no develop source; the CLI reports the profile and lock | Acceptance gates |
| `just citlali-real-workdir` | The installed CLI reduces observation 149101 and writes FITS products for a1100, a1400 and a2000 | Acceptance gates |
| `just check` | `unit` and `spack-matrix` | |

Each `tula-*`, `acceptance` and `snapshot` gate runs GCC 14 and LLVM 20.
Every Spack gate takes the Spack command as its first argument
(`just tula-matrix ~/spack/bin/spack`). `tula-matrix` also takes a case name
and a lane (`just tula-matrix spack fitting gcc14`); both default to `all`.
`citlali-real-workdir` takes the lane (`gcc14` by default) and needs
`acceptance-matrix` first. The container's `/opt/spack` installs into a store that only
root can write; run the gates with a Spack the user can install with.

A gate fails when a test fails, or when a required real-data test did not run
or did not pass. Other tests may skip; for example, Citlali skips the tests
whose evidence manifests are not configured.

The macOS lane (Homebrew LLVM 20) is verified in a `tolteca_deploy`
location, not by these gates.

## Gate environments

```text
environments/
├── integration/tula_ccfits/<case>/          one CCfits provider case
└── acceptance/
    ├── config/                              shared configuration scopes
    ├── development/{gcc14,llvm20}/          the chain from the sibling checkouts
    └── snapshot/unity/{gcc14,llvm20}/       the chain from commits
```

You can run any environment with Spack directly:

```console
spack -e environments/acceptance/development/gcc14 concretize --force
spack -e environments/acceptance/development/gcc14 \
  install --test=all --overwrite --show-log-on-error
```

Spack writes `spack.lock`, `.spack-view/` and `.spack-stage/` beside each
`spack.yaml`; Git ignores them. These environments are test fixtures; deploy
with a `tolteca_deploy` location instead.

`tula-matrix` writes its environments to `build/tula-matrix/<case>/<compiler>/`
with the `spack_repo/develop.yaml` files of TulaCMake and Tula. Its cases are
`core` and each component variant of the `tula` recipe; each needs an
installed consumer `tests/<component>_consumer/` in Tula.

## Add a Tula component case

1. Add an adapter in `packages/` only where the component needs a library
   that has none.
2. In Tula, add the component's variant and edges and an installed consumer
   `tests/<component>_consumer/`.
3. Run `just tula-matrix spack <component>`.
