set shell := ["bash", "-euo", "pipefail", "-c"]

root := justfile_directory()
build_root := root / "build"
spack_root := root / "examples/spack"

default:
    @just --list

# Validate repository-owned relative includes in every Spack manifest.
environment-manifests:
    uv run --isolated --with pyyaml python \
        "{{ root }}/tests/check_spack_manifest_paths.py" \
        --root "{{ root }}"

# Configure, build, and test the installed TulaCMake consumer fixture.
unit: environment-manifests
    cmake --fresh -S "{{ root }}" -B "{{ build_root }}/unit" -G Ninja \
        -DCMAKE_BUILD_TYPE=Debug
    cmake --build "{{ build_root }}/unit" --parallel
    ctest --test-dir "{{ build_root }}/unit" --output-on-failure

# Concretize, test, install, and run both GCC 14 vertical-slice environments.
spack-matrix spack="spack": environment-manifests
    #!/usr/bin/env bash
    set -euo pipefail
    spack_cmd="{{ spack }}"
    common=(-C "{{ spack_root }}/config" -C "{{ spack_root }}/config/devcontainer")

    run_environment() {
        local name="$1"
        local expected="$2"
        local environment="{{ spack_root }}/environments/$name"

        "$spack_cmd" "${common[@]}" -e "$environment" concretize --force
        # Develop specs keep a stable DAG hash while their source changes.
        # Overwrite ensures this acceptance test exercises the current checkout.
        "$spack_cmd" "${common[@]}" -e "$environment" install \
            --yes-to-all \
            --test=all \
            --overwrite \
            --show-log-on-error
        "$spack_cmd" "${common[@]}" -e "$environment" find -clv

        local output
        output="$("$environment/.spack-view/bin/tula_downstream" 2>&1)"
        printf '%s\n' "$output"
        grep -F "$expected" <<<"$output"
    }

    run_environment \
        default \
        "libA=vanilla perflibs.openmp=enabled libB=fast"
    run_environment \
        alternate \
        "libA=chocolate perflibs.openmp=disabled libB=safe"

# Run the complete CMake and Spack acceptance surface.
check spack="spack": unit
    just spack-matrix "{{ spack }}"

# Build, test and consume each Tula component case under GCC 14 and LLVM 20.
# The cases and their closures come from Tula's `tests/components.yaml`.
# Spack keeps the caller's Python, not the runner's isolated one.
tula-matrix spack="spack" case="all" compiler="all": environment-manifests
    SPACK_PYTHON="${SPACK_PYTHON:-$(command -v python3)}" \
    uv run --isolated --with pyyaml python \
        "{{ root }}/tests/run_tula_matrix.py" \
        --spack "{{ spack }}" \
        --root "{{ root }}" \
        --tula "{{ root }}/../tula" \
        --build "{{ build_root }}/tula-matrix" \
        --case "{{ case }}" \
        --compiler "{{ compiler }}"

# Verify the CCfits API and its CFITSIO dependency with external and source providers.
tula-ccfits-matrix spack="spack": environment-manifests
    #!/usr/bin/env bash
    set -euo pipefail
    spack_cmd="{{ spack }}"
    environments="{{ root }}/environments/integration/tula_ccfits"

    for case_spec in \
        gcc14_external:external \
        llvm20_external:external \
        gcc14_source:source \
        llvm20_source:source; do
        environment_name="${case_spec%%:*}"
        provider="${case_spec##*:}"
        environment="${environments}/${environment_name}"

        "$spack_cmd" -e "$environment" concretize --force
        dag="$("$spack_cmd" -e "$environment" find -cd)"
        for required in tula-ccfits ccfits cfitsio; do
            grep -F "$required" <<<"$dag"
        done

        # The matrix owns its compiled consumer below. Dependency package test
        # suites are outside this boundary and can be platform-sensitive.
        "$spack_cmd" -e "$environment" install \
            --yes-to-all \
            --test=root \
            --overwrite \
            --show-log-on-error

        for dependency in cfitsio ccfits; do
            prefix="$("$spack_cmd" -e "$environment" location -i "$dependency")"
            if [[ "$provider" == external && "$prefix" != /usr ]]; then
                echo "Expected external ${dependency}, got ${prefix}" >&2
                exit 1
            fi
            if [[ "$provider" == source && "$prefix" == /usr ]]; then
                echo "Expected source-built ${dependency}, got ${prefix}" >&2
                exit 1
            fi
        done

        adapter_prefix="$("$spack_cmd" -e "$environment" location -i tula-ccfits)"
        consumer_build="{{ build_root }}/ccfits-consumer/${environment_name}"
        "$spack_cmd" -e "$environment" build-env tula-ccfits -- \
            cmake --fresh \
                -S "{{ root }}/tests/ccfits_consumer" \
                -B "$consumer_build" \
                -G Ninja \
                -DCMAKE_BUILD_TYPE=Release \
                -DCMAKE_PREFIX_PATH="$adapter_prefix"
        "$spack_cmd" -e "$environment" build-env tula-ccfits -- \
            cmake --build "$consumer_build" --parallel
        "$spack_cmd" -e "$environment" build-env tula-ccfits -- \
            ctest --test-dir "$consumer_build" --output-on-failure
    done

# Build the local-development acceptance chain with GCC 14 and LLVM 20.
acceptance-matrix spack="spack": environment-manifests
    #!/usr/bin/env bash
    set -euo pipefail
    spack_cmd="{{ spack }}"
    acceptance="{{ root }}/environments/acceptance/development"

    run_consumer() {
        local environment="$1"
        local package="$2"
        local repository="$3"
        local compiler="$4"
        local prefix build
        prefix="$("$spack_cmd" -e "$environment" location -i "$package")"
        build="{{ build_root }}/installed-consumers/${compiler}/${repository}"
        mkdir -p "$build"
        "$spack_cmd" -e "$environment" build-env "$package" -- \
            cmake --fresh \
                -S "{{ root }}/../${repository}/tests/installed_consumer" \
                -B "$build" \
                -G Ninja \
                -DCMAKE_BUILD_TYPE=Release \
                -DCMAKE_PREFIX_PATH="$prefix"
        "$spack_cmd" -e "$environment" build-env "$package" -- \
            cmake --build "$build" --parallel
        "$spack_cmd" -e "$environment" build-env "$package" -- \
            ctest --test-dir "$build" --output-on-failure
    }

    assert_package_tests() {
        local environment="$1"
        local package="$2"
        # A prefix of the required real-data test's name.
        local required_test="$3"
        local prefix log
        prefix="$("$spack_cmd" -e "$environment" location -i "$package")"
        log="${prefix}/.spack/install-time-test-log.txt"
        test -f "$log"
        # Packages add tests; require a complete pass, not a fixed count.
        grep -E "100% tests passed, 0 tests failed out of [1-9][0-9]*" "$log"
        # Other tests may skip without their opt-in evidence; the required
        # real-data test must run and pass.
        local results
        results="$(grep -E "Test +#[0-9]+: " "$log" | grep -F "$required_test" || true)"
        if [[ -z "$results" ]]; then
            echo "${package} package tests lack ${required_test}" >&2
            exit 1
        fi
        printf '%s\n' "$results"
        if grep -v -E "[[:space:]]Passed[[:space:]]" <<<"$results"; then
            echo "${package} required test ${required_test} did not pass" >&2
            exit 1
        fi
    }

    for compiler in gcc14 llvm20; do
        environment="${acceptance}/${compiler}"
        "$spack_cmd" -e "$environment" concretize --force
        "$spack_cmd" -e "$environment" install \
            --yes-to-all \
            --test=all \
            --overwrite \
            --show-log-on-error
        assert_package_tests \
            "$environment" tula tula::ecsv_reader_real_tunes
        assert_package_tests \
            "$environment" kidscpp \
            kidscpp::ToltecTimeStream.ReadsRealMetadataAndSlice
        assert_package_tests \
            "$environment" citlali \
            citlali::KidsDataProc.PreservesReaderSlice
        run_consumer "$environment" tula tula "$compiler"
        run_consumer "$environment" kidscpp kidscpp "$compiler"
        run_consumer "$environment" citlali citlali "$compiler"
        "$("$spack_cmd" -e "$environment" location -i citlali)/bin/citlali" \
            --version
    done

# Run the installed Citlali CLI on the complete observation 149101 fixture.
citlali-real-workdir spack="spack" compiler="gcc14": environment-manifests
    #!/usr/bin/env bash
    set -euo pipefail
    spack_cmd="{{ spack }}"
    environment="{{ root }}/environments/acceptance/development/{{ compiler }}"
    workdir="{{ root }}/../tolteca_test_data/tolteca_workdir"
    config="redu/citlali_o149101_0_2_c1.yaml"
    output_root="/tmp/citlali-o149101-output"
    log="{{ build_root }}/citlali-real-workdir/{{ compiler }}.log"

    test -f "$workdir/$config"
    test -f "$workdir/data/apt_149101_matched.ecsv"
    test -e \
        "$workdir/data/toltec0_149101_000_0002_2026_01_19_08_21_50.nc"

    prefix="$("$spack_cmd" -e "$environment" location -i citlali)"
    mkdir -p "$output_root" "$(dirname "$log")"
    (
        cd "$workdir"
        "$prefix/bin/citlali" "$config"
    ) 2>&1 | tee "$log"

    for array in a1100 a1400 a2000; do
        test -n "$(
            find "$output_root" -type f \
                -name "toltec_commissioning_${array}_science_149101_filtered_citlali.fits" \
                -print -quit
        )"
    done

# Build immutable package snapshots without Spack develop paths. Local Git URL
# redirects exercise the exact commits before the recipe revisions are pushed.
snapshot-matrix spack="spack": environment-manifests
    #!/usr/bin/env bash
    set -euo pipefail
    spack_cmd="{{ spack }}"
    snapshots="{{ root }}/environments/acceptance/snapshot/unity"
    workspace="$(dirname "{{ root }}")"

    export GIT_CONFIG_COUNT=4
    export GIT_CONFIG_KEY_0="url.file://${workspace}/tula_cmake.insteadOf"
    export GIT_CONFIG_VALUE_0=https://github.com/toltec-astro/tula_cmake.git
    export GIT_CONFIG_KEY_1="url.file://${workspace}/tula.insteadOf"
    export GIT_CONFIG_VALUE_1=https://github.com/toltec-astro/tula.git
    export GIT_CONFIG_KEY_2="url.file://${workspace}/kidscpp.insteadOf"
    export GIT_CONFIG_VALUE_2=https://github.com/toltec-astro/kidscpp.git
    export GIT_CONFIG_KEY_3="url.file://${workspace}/citlali.insteadOf"
    export GIT_CONFIG_VALUE_3=https://github.com/toltec-astro/citlali.git

    for compiler in gcc14 llvm20; do
        environment="${snapshots}/${compiler}"
        "$spack_cmd" -e "$environment" concretize --force
        export TOLTECA_SPACK_PROFILE="snapshot/unity-${compiler}"
        export TOLTECA_SPACK_LOCK_SHA256
        TOLTECA_SPACK_LOCK_SHA256="$(sha256sum "$environment/spack.lock" | cut -d' ' -f1)"
        "$spack_cmd" -e "$environment" install \
            --yes-to-all \
            --test=all \
            --overwrite \
            --show-log-on-error

        concrete="$("$spack_cmd" -e "$environment" find -clv)"
        printf '%s\n' "$concrete"
        if grep -F "dev_path=" <<<"$concrete"; then
            echo "Release graph unexpectedly contains a develop source" >&2
            exit 1
        fi

        prefix="$("$spack_cmd" -e "$environment" location -i citlali)"
        version="$($prefix/bin/citlali --version 2>&1)"
        printf '%s\n' "$version"
        grep -F "profile=snapshot/unity-${compiler}" <<<"$version"
        grep -F "lock=${TOLTECA_SPACK_LOCK_SHA256}" <<<"$version"
    done
