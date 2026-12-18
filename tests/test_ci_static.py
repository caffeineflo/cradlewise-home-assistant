import re
from pathlib import Path

import tomllib
import yaml


def test_dockerfile_installs_from_uv_lock():
    dockerfile = Path("Dockerfile").read_text()

    assert "uv.lock" in dockerfile
    assert "uv sync --locked" in dockerfile
    assert "pip install --no-cache-dir -e ." not in dockerfile


def test_dockerfile_runs_the_copied_source_instead_of_a_cached_project_wheel():
    dockerfile = Path("Dockerfile").read_text()

    assert 'ENTRYPOINT ["python", "-m", "cradlewise_local"]' in dockerfile


def test_dockerfile_installs_mqtt_ca_pin_console_script():
    dockerfile = Path("Dockerfile").read_text()
    source_stage = dockerfile.split("COPY cradlewise_local ./cradlewise_local", 1)[1]

    assert "uv sync --locked --no-dev" in source_stage
    assert "test -x /app/.venv/bin/cradlewise-pin-mqtt-ca" in source_stage


def test_dockerfile_smoke_tests_native_runtime_imports():
    dockerfile = Path("Dockerfile").read_text()

    assert (
        'python -c "import aiortc, boto3, cryptography.x509, cradlewise_local"'
        in dockerfile
    )


def test_dockerfile_avoids_unreliable_arm64_openssl_capability_detection():
    dockerfile = Path("Dockerfile").read_text()

    assert "OPENSSL_armcap=0" in dockerfile


def test_dockerfile_and_ci_include_the_standalone_client_package():
    dockerfile = Path("Dockerfile").read_text()
    workflow = Path(".github/workflows/tests.yml").read_text()

    assert "COPY packages/cradlewise-client" in dockerfile
    assert "uv build --package cradlewise-client" in workflow


def test_bridge_image_includes_inactive_observability_extra():
    dockerfile = Path("Dockerfile").read_text()
    project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
    extra = project["optional-dependencies"]["observability"]

    assert "--extra observability" in dockerfile
    assert any(
        dep.startswith("sentry-sdk>=3.") and dep.endswith(",<4.0.0") for dep in extra
    )


def test_ci_builds_bridge_image_without_publishing():
    workflow = Path(".github/workflows/bridge-image.yml").read_text()

    assert "docker/build-push-action@" in workflow and "push: false" in workflow


def test_ci_and_release_build_bridge_for_amd64_and_arm64():
    image_workflow = yaml.safe_load(
        Path(".github/workflows/bridge-image.yml").read_text()
    )
    matrix = image_workflow["jobs"]["image"]["strategy"]["matrix"]["include"]
    assert matrix == [
        {"arch": "amd64", "runner": "ubuntu-24.04"},
        {"arch": "arm64", "runner": "ubuntu-24.04-arm"},
    ]
    for filename in ("tests.yml", "release.yml"):
        workflow = yaml.safe_load(Path(f".github/workflows/{filename}").read_text())
        assert workflow["jobs"]["bridge-image-build"]["uses"] == (
            "./.github/workflows/bridge-image.yml"
        )


def test_ci_actions_are_pinned_to_full_commit_shas():
    workflows = "\n".join(
        path.read_text() for path in Path(".github/workflows").glob("*.yml")
    )
    action_references = re.findall(r"uses: [^\s]+@([^\s]+)", workflows)

    assert all(re.fullmatch(r"[0-9a-f]{40}", ref) for ref in action_references)


def test_ci_cancels_superseded_pull_request_runs():
    workflow = Path(".github/workflows/tests.yml").read_text()

    assert (
        "group: ci-${{ github.event.pull_request.number || github.ref }}" in workflow
        and "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in workflow
    )


def test_ci_and_release_reject_stale_uv_lockfiles():
    workflows = "\n".join(
        path.read_text() for path in Path(".github/workflows").glob("*.yml")
    )

    assert "--locked" in workflows and "--frozen" not in workflows


def test_dependabot_updates_the_uv_lockfile():
    dependabot = Path(".github/dependabot.yml").read_text()

    assert "package-ecosystem: uv" in dependabot


def test_dependabot_python_updates_are_not_suppressed_by_ha_test_pins():
    dependabot = Path(".github/dependabot.yml").read_text()
    python_updates = dependabot.split("package-ecosystem: uv", 1)[1].split(
        "package-ecosystem: github-actions",
        1,
    )[0]
    project = Path("pyproject.toml").read_text()

    assert "ignore:" not in python_updates and "ha-test =" not in project


def test_ci_jobs_have_explicit_timeouts():
    for filename in ("tests.yml", "bridge-image.yml", "image-security.yml"):
        workflow = yaml.safe_load(Path(f".github/workflows/{filename}").read_text())
        assert all(
            "timeout-minutes" in job or "uses" in job
            for job in workflow["jobs"].values()
        )


def test_final_runtime_excludes_build_tools_and_is_smoke_tested_offline():
    smoke = Path("tests/bridge_image_smoke.py").read_text()
    dockerfile = Path("Dockerfile").read_text()
    runtime = dockerfile.split("FROM runtime-base AS runtime", 1)[1]
    workflow = Path(".github/workflows/bridge-image.yml").read_text()

    assert "pip uninstall --yes pip" in dockerfile
    assert "COPY --from=build --chown=10001:10001 /app /app" in runtime
    assert "/uv" not in runtime
    assert all(
        option in workflow
        for option in (
            "--network none",
            "--read-only",
            "--cap-drop ALL",
            "--pids-limit 256",
            "--entrypoint ffmpeg",
        )
    )
    assert "tests/bridge_image_smoke.py" in workflow
    assert "no-cache-filters: runtime-base" in workflow
    assert "getFingerprints()" in smoke and "os.getuid() == 10001" in smoke


def test_full_image_reports_keep_unfixed_findings_but_gate_fixable_highs():
    for filename in ("bridge-image.yml", "image-security.yml"):
        workflow = yaml.safe_load(Path(f".github/workflows/{filename}").read_text())
        job = next(iter(workflow["jobs"].values()))
        scans = [
            step["run"] for step in job["steps"] if "trivy image" in step.get("run", "")
        ]
        report = next(scan for scan in scans if "--format json" in scan)
        gate = next(scan for scan in scans if "--exit-code 1" in scan)
        assert "--ignore-unfixed" not in report and "--severity" not in report
        assert "--ignore-unfixed" in gate and "--severity HIGH,CRITICAL" in gate
        assert "--ignorefile" not in report + gate


def test_releases_validate_versions_and_all_artifacts_before_either_publish():
    workflow = yaml.safe_load(Path(".github/workflows/release.yml").read_text())
    jobs = workflow["jobs"]
    for job_name in ("client-package-build", "bridge-image-build"):
        assert "release-versions" in jobs[job_name]["needs"]
    for job_name in ("client-package-publish", "bridge-image-publish"):
        assert {"client-package-build", "bridge-image-build"} <= set(
            jobs[job_name]["needs"]
        )
    publish = str(jobs["bridge-image-publish"])
    assert "docker load --input" in publish and "imagetools create" in publish
    assert "docker/build-push-action" not in publish


def test_required_bridge_check_fails_when_image_jobs_fail_or_are_skipped():
    workflow = yaml.safe_load(Path(".github/workflows/tests.yml").read_text())
    gate = workflow["jobs"]["bridge-image-check"]

    assert gate["needs"] == "bridge-image-build"
    assert gate["if"] == "always()"
    assert gate["steps"][0]["run"] == 'test "$IMAGE_RESULT" = success'


def test_ci_blocks_new_high_severity_dependency_vulnerabilities():
    workflow = yaml.safe_load(Path(".github/workflows/tests.yml").read_text())
    job = workflow["jobs"]["dependency-review"]
    assert job["if"] == "github.event_name == 'pull_request'"
    assert any(
        re.fullmatch(
            r"actions/dependency-review-action@[0-9a-f]{40}", step.get("uses", "")
        )
        and step["with"]["fail-on-severity"] == "high"
        for step in job["steps"]
    )


def test_release_package_write_permission_is_bridge_publish_only():
    workflow = Path(".github/workflows/release.yml").read_text()
    publish_job = workflow.split("  bridge-image-publish:", 1)[1].split(
        "  github-release:", 1
    )[0]

    assert (
        "packages: write" in publish_job
        and "ghcr.io/caffeineflo/cradlewise-local-bridge" in workflow
        and 'docker push "$ref"' in publish_job
    )


def test_client_publish_uses_trusted_publishing_without_repository_checkout():
    workflow = Path(".github/workflows/release.yml").read_text()
    publish_job = workflow.split("  client-package-publish:", 1)[1].split(
        "  bridge-image-publish:", 1
    )[0]

    assert (
        "environment: pypi" in publish_job
        and "id-token: write" in publish_job
        and "pypa/gh-action-pypi-publish@" in publish_job
        and "actions/checkout@" not in publish_job
    )


def test_client_release_build_requires_all_unprivileged_gates():
    workflow = Path(".github/workflows/release.yml").read_text()
    build_job = workflow.split("  client-package-build:", 1)[1].split(
        "  client-package-publish:", 1
    )[0]
    needs_block = build_job.split("    needs:", 1)[1].split("\n\n", 1)[0]
    required_jobs = set(re.findall(r"^      - (.+)$", needs_block, re.MULTILINE))

    assert (
        required_jobs
        == {
            "release-versions",
            "dependabot-audit",
            "test",
            "lint",
            "home-assistant-test",
            "home-assistant-validation",
        }
        and "actions/upload-artifact@" in build_job
        and "id-token: write" not in build_job
    )


def test_bridge_release_requires_dependabot_audit():
    workflow = Path(".github/workflows/release.yml").read_text()
    publish_job = workflow.split("  bridge-image-publish:", 1)[1].split(
        "  github-release:", 1
    )[0]
    needs_block = publish_job.split("    needs:", 1)[1].split("\n    permissions:", 1)[
        0
    ]

    assert "      - dependabot-audit" in needs_block


def test_release_dependabot_audit_queries_open_alerts_and_fails_closed():
    workflow = Path(".github/workflows/release.yml").read_text()
    audit_job = workflow.split("  dependabot-audit:", 1)[1].split("  test:", 1)[0]

    assert (
        "permissions: read-all" in audit_job
        and "dependabot/alerts?state=open" in audit_job
        and "exit 1" in audit_job
    )


def test_release_workflow_is_tag_only_and_creates_full_github_release():
    workflow = Path(".github/workflows/release.yml").read_text()

    assert (
        'tags:\n      - "v*"' in workflow
        and "gh release create" in workflow
        and "client-package-publish" in workflow
        and "bridge-image-publish" in workflow
    )


def test_ci_pull_request_build_has_read_only_permissions():
    workflow = Path(".github/workflows/tests.yml").read_text()
    check_job = workflow.split("  bridge-image-check:", 1)[1]

    assert "packages: write" not in check_job


def test_ci_runs_lint_and_home_assistant_validation():
    workflow = Path(".github/workflows/tests.yml").read_text()

    assert (
        "ruff check" in workflow
        and "hassfest" in workflow
        and "hacs/action" in workflow
    )


def test_ci_and_release_test_supported_and_current_home_assistant():
    workflows = "\n".join(
        Path(filename).read_text()
        for filename in (
            ".github/workflows/tests.yml",
            ".github/workflows/release.yml",
        )
    )

    assert workflows.count('home-assistant-version: "2026.6.0"') == 2
    assert workflows.count('home-assistant-version: "2026.10.1"') == 2
    assert workflows.count("Verify state-only imports without media dependencies") == 2
    assert workflows.count("Install the tested Home Assistant media requirements") == 2
    assert workflows.count('requirements.extend(manifest["requirements"])') == 2
    assert workflows.count("needs: home-assistant-versions") == 2


def test_hacs_validation_activates_when_repository_is_public():
    workflow = Path(".github/workflows/tests.yml").read_text()
    hacs_step = workflow.split("      - name: Run HACS validation", 1)[1].split(
        "\n\n", 1
    )[0]

    assert "if: github.event.repository.private == false" in hacs_step
    assert "ignore:" not in hacs_step


def test_dockerfile_runs_as_non_root_with_healthcheck():
    dockerfile = Path("Dockerfile").read_text()

    assert (
        "USER 10001:10001" in dockerfile
        and "HEALTHCHECK" in dockerfile
        and "127.0.0.1:8080/live" in dockerfile
    )


def test_compose_pins_and_authenticates_media_server():
    compose = Path("examples/docker-compose.yaml").read_text()

    assert (
        "bluenviron/mediamtx:1.19.2@sha256:" in compose
        and "AUTHINTERNALUSERS" in compose
    )


def test_compose_uses_versioned_published_bridge_image():
    compose = Path("examples/docker-compose.yaml").read_text()

    assert (
        "ghcr.io/caffeineflo/cradlewise-local-bridge:" in compose
        and "build:" not in compose
    )
