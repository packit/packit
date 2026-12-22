# Copyright Contributors to the Packit project.
# SPDX-License-Identifier: MIT

import pathlib
from contextlib import suppress as does_not_raise

import git
import pytest
from bugzilla import Bugzilla
from flexmock import flexmock
from munch import Munch
from ogr.exceptions import APIException
from ogr.services.forgejo.project import ForgejoProject
from ogr.services.gitlab.project import GitlabProject
from ogr.services.pagure.project import PagureProject

from packit import api
from packit import api as packit_api
from packit.actions import ActionName
from packit.api import PackitAPI
from packit.config import CommonPackageConfig, PackageConfig, RunCommandType
from packit.config.common_package_config import Deployment
from packit.config.config import Config
from packit.config.job_config import (
    JobConfig,
    JobConfigTriggerType,
    JobType,
)
from packit.config.requirements import LabelRequirementsConfig, RequirementsConfig
from packit.constants import (
    SYNC_RELEASE_PR_CHANGED_CONFIG_NOTE,
    SYNC_RELEASE_PR_FORCE_PUSH_WARNING,
    SYNC_RELEASE_PR_RAWHIDE_BODHI_STEP,
    SYNC_RELEASE_PR_STALE_CONFIG_NOTE,
    SYNC_RELEASE_PR_UNKNOWN_CONFIG_CHANGE_NOTE,
    SYNC_RELEASE_PR_UNKNOWN_STEPS_NOTE,
)
from packit.copr_helper import CoprHelper
from packit.distgit import DistGit
from packit.exceptions import (
    PackitConfigException,
    PackitException,
    ReleaseSkippedPackitException,
)
from packit.local_project import LocalProjectBuilder
from packit.patches import PatchGenerator
from packit.sync import SyncFilesItem
from packit.utils.changelog_helper import ChangelogHelper


def build_dict(copr_url, id):
    """Create a build object which uses 'copr_url' and 'id'."""
    # copr_client.build_proxy.get(build_id) response
    return Munch(
        {
            "chroots": [
                "fedora-29-x86_64",
                "fedora-30-x86_64",
                "fedora-rawhide-x86_64",
            ],
            "ended_on": 1566377991,
            "id": str(id),
            "ownername": "packit",
            "project_dirname": "packit-service-ogr-160",
            "projectname": "packit-service-ogr-160",
            "repo_url": f"{copr_url}/results/packit/packit-service-ogr-160",
            "source_package": {
                "name": "python-ogr",
                "url": "https://copr-be.cloud.fedoraproject.org/results/"
                "packit/packit-service-ogr-160/srpm-builds/01010428/"
                "python-ogr-0.6.1.dev51ge88ac83-1.fc30.src.rpm",
                "version": "0.6.1.dev51+ge88ac83-1.fc30",
            },
            "started_on": 1566377844,
            "state": "succeeded",
            "submitted_on": 1566377764,
            "submitter": "packit",
        },
    )


def copr_helper(copr_url):
    """Create a mock CoprHelper, with a copr_client configured with 'copr_url'."""
    helper = CoprHelper(flexmock())
    helper._copr_client = flexmock(config={"copr_url": copr_url})
    return helper


testdata = [
    pytest.param(
        copr_helper("https://supr.copr"),
        build_dict("https://supr.copr", 1010428),
        "https://supr.copr/coprs/build/1010428/",
        id="user",
    ),
    # The name "group" bellow is kept for historical reasons.
    # These Copr permalinks have no information in them regarding who
    # the owner of the build is (although they will have, once they redirect).
    pytest.param(
        copr_helper("https://group.copr"),
        build_dict("https://group.copr", 1010430),
        "https://group.copr/coprs/build/1010430/",
        id="group",
    ),
]


@pytest.fixture
def api_mock(config_mock, package_config_mock, upstream_mock, distgit_mock):
    api = PackitAPI(config=config_mock, package_config=package_config_mock)
    flexmock(api)
    api._up = upstream_mock
    api._dg = distgit_mock
    api.should_receive("_prepare_files_to_sync").and_return([])
    api.should_receive("_handle_sources")
    api.should_receive("_get_sandcastle_exec_dir").and_return("sandcastle-exec-dir")
    return api


@pytest.mark.parametrize(
    "helper,build,web_url",
    testdata,
)
class TestPackitAPI:
    def test_copr_web_build_url(self, helper, build, web_url):
        assert helper.copr_web_build_url(build) == web_url


@pytest.mark.parametrize(
    "version, tag, get_latest_released_return, get_specfile_version_return, expectation",
    [
        pytest.param(
            "1.1.1",
            None,
            None,
            "0",
            does_not_raise(),
            id="version_set(CLI_explicit)",
        ),
        pytest.param(
            None,
            "v1.1.1",
            None,
            "0",
            does_not_raise(),
            id="tag_set(service_mode)",
        ),
        pytest.param(
            "1.1",
            "v1.1.1",
            None,
            None,
            pytest.raises(PackitException),
            id="both_set(CLI_wrong_usage)",
        ),
        pytest.param(
            None,
            None,
            "1.1",
            "0",
            does_not_raise(),
            id="none_set(CLI_version_from_upstream_release_monitoring)",
        ),
        pytest.param(
            None,
            None,
            None,
            None,
            pytest.raises(PackitException),
            id="none_set(CLI_version_not_in_upstream_release_monitoring)",
        ),
    ],
)
def test_sync_release_version_tag_processing(
    version,
    tag,
    get_latest_released_return,
    get_specfile_version_return,
    expectation,
    api_mock,
):
    api_mock.up.package_config.upstream_tag_template = "v{version}"
    api_mock.up.should_receive("get_latest_released_version").and_return(
        get_latest_released_return,
    )
    api_mock.up.should_receive("get_specfile_version").and_return(
        get_specfile_version_return,
    )
    api_mock.up.should_receive("specfile").and_return(
        flexmock().should_receive("reload").mock(),
    )
    api_mock.up.package_config.should_receive("get_base_env").and_return({})
    api_mock.dg.should_receive("get_specfile_version").and_return("0")
    api_mock.dg.should_receive("specfile").and_return(
        flexmock().should_receive("reload").mock(),
    )
    api_mock.should_receive("_prepare_files_to_sync").with_args(
        files_to_sync=[],
        full_version=version,
        upstream_tag=tag,
    )
    api_mock.should_receive("push_and_create_pr").and_return(flexmock())
    flexmock(PatchGenerator).should_receive("undo_identical")
    versions = [version] if version else []
    with expectation:
        api_mock.sync_release(versions=versions, tag=tag, dist_git_branch="_")


def test_sync_release_do_not_create_sync_note(api_mock):
    flexmock(PatchGenerator).should_receive("undo_identical")
    flexmock(pathlib.Path).should_receive("write_text").never()
    api_mock.up.should_receive("get_specfile_version").and_return("0")
    api_mock.up.should_receive("specfile").and_return(
        flexmock().should_receive("reload").mock(),
    )
    api_mock.up.package_config.should_receive("get_base_env").and_return({})
    api_mock.up.package_config.create_sync_note = False
    api_mock.dg.should_receive("get_specfile_version").and_return("0")
    api_mock.dg.should_receive("specfile").and_return(
        flexmock().should_receive("reload").mock(),
    )
    api_mock.should_receive("push_and_create_pr").and_return(flexmock())
    api_mock.sync_release(versions=["1.1"], dist_git_branch="_")


def test_sync_release_create_sync_note(api_mock):
    flexmock(PatchGenerator).should_receive("undo_identical")
    flexmock(pathlib.Path).should_receive("write_text").once()
    api_mock.up.should_receive("get_specfile_version").and_return("0")
    api_mock.up.should_receive("specfile").and_return(
        flexmock().should_receive("reload").mock(),
    )
    api_mock.up.package_config.should_receive("get_base_env").and_return({})
    api_mock.dg.should_receive("get_specfile_version").and_return("0")
    api_mock.dg.should_receive("specfile").and_return(
        flexmock().should_receive("reload").mock(),
    )
    api_mock.should_receive("push_and_create_pr").and_return(flexmock())
    api_mock.sync_release(versions=["1.1"], dist_git_branch="_")


def test_common_env(api_mock):
    env = api_mock.common_env()
    assert env == {
        "PACKIT_DOWNSTREAM_REPO": "/mock_dir/sandcastle/dist-git",
        "PACKIT_UPSTREAM_REPO": "/mock_dir/sandcastle/local-project",
        "PACKIT_PWD": "/mock_dir/sandcastle/local-project",
    }
    api_mock.config.command_handler = RunCommandType.sandcastle
    env = api_mock.common_env()
    assert env == {
        "PACKIT_DOWNSTREAM_REPO": "/mock_dir/sandcastle/sandcastle-exec-dir/dist-git",
        "PACKIT_UPSTREAM_REPO": "/mock_dir/sandcastle/sandcastle-exec-dir/local-project",
        "PACKIT_PWD": "/mock_dir/sandcastle/sandcastle-exec-dir/local-project",
    }


@pytest.mark.parametrize(
    "path, downstream_package_name, expectation",
    [
        pytest.param("/systemd", "systemd", "systemd", id="both_set"),
        pytest.param(None, "systemd", "systemd", id="both_set"),
        pytest.param("/systemd", None, "systemd", id="both_set"),
        pytest.param(None, None, None, id="none_set"),
    ],
)
def test_dg_downstream_package_name_is_set(
    api_mock,
    path,
    downstream_package_name,
    expectation,
):
    api_mock._dg = None
    api_mock.package_config.downstream_package_name = downstream_package_name
    api_mock.downstream_local_project = LocalProjectBuilder().build(working_dir=path)
    assert api_mock.dg.package_config.downstream_package_name == expectation


def test_sync_release_sync_files_call(config_mock, upstream_mock, distgit_mock):
    pc = PackageConfig(
        packages={
            "package": CommonPackageConfig(
                specfile_path="xxx",
                files_to_sync=[
                    SyncFilesItem(
                        ["src/a"],
                        "dest",
                        filters=["dummy filter"],
                        mkpath=True,
                        delete=True,
                    ),
                ],
                upstream_package_name="test_package_name",
                downstream_package_name="test_package_name",
                upstream_tag_template="_",
                upstream_project_url="_",
                upstream_ref="_",
            ),
        },
    )
    upstream_mock.package_config = pc
    distgit_mock.package_config = pc
    api = PackitAPI(config=config_mock, package_config=pc)
    flexmock(api)
    api._up = upstream_mock
    api._dg = distgit_mock
    api.should_receive("_handle_sources")
    flexmock(PatchGenerator).should_receive("undo_identical")
    flexmock(pathlib.Path).should_receive("write_text").once()
    api.up.should_receive("get_specfile_version").and_return("0")
    api.up.should_receive("specfile").and_return(
        flexmock().should_receive("reload").mock(),
    )
    api.dg.should_receive("get_specfile_version").and_return("0")
    api.dg.should_receive("specfile").and_return(
        flexmock().should_receive("reload").mock(),
    )
    api.should_receive("push_and_create_pr").and_return(flexmock())
    flexmock(ChangelogHelper).should_receive("update_dist_git")

    flexmock(packit_api).should_receive("sync_files").with_args(
        [
            SyncFilesItem(
                src=["/mock_dir/sandcastle/local-project/src/a"],
                dest="/mock_dir/sandcastle/dist-git/dest",
                mkpath=True,
                delete=True,
                filters=["dummy filter"],
            ),
        ],
    )

    api.sync_release(versions=["1.1"], dist_git_branch="_")


@pytest.mark.parametrize(
    "pr_description, project",
    [
        pytest.param(
            (
                "Upstream tag: _\nUpstream commit: _\n"
                "\nWhen this PR is merged:\n"
                "- Packit will **NOT** automatically build the package in Koji\n"
                "- Packit will **NOT** automatically create a Bodhi update\n"
                f"{SYNC_RELEASE_PR_STALE_CONFIG_NOTE}"
                "\n---\n\n"
                "**Warning:** Packit uses force push when updating this pull request. "
                "If a new upstream release is synced, any changes you push to this branch "
                "will be overwritten.\n\n"
                "If you need to do any change in this pull request, you can fetch the source "
                "branch from Packit's fork and push directly to it "
                "(maintainer edits should be allowed on this pull request):\n"
                "```\n"
                "cd package\n"
                "git remote add packit ssh://git@pkgs.fedoraproject.org/packit/package.git\n"
                "git fetch packit refs/heads/_-update\n"
                "git switch _-update\n"
                "# make your changes, then:\n"
                "git push packit _-update\n"
                "```"
                "\n\n---\n\n"
                "If you have the `koji_build` job configured as well, make sure to configure "
                "the `allowed_pr_authors` and/or `allowed_committers` (see [the docs]"
                "(https://packit.dev/docs/configuration/downstream/koji_build#"
                "optional-parameters)) "
                "since by default, Packit reacts only to its own PRs.\n"
                "\n---\n\n"
                "Before pushing builds/updates, please remember to check the new "
                "version against the "
                "[packaging guidelines](https://docs.fedoraproject.org/en-US/packaging-guidelines/).\n\n"
                "For example, please:\n\n"
                "- check that the new sources only contain permissible content\n"
                "- check that the license of the new version has not changed\n"
                "- check for any API/ABI and other changes that may break dependent packages\n"
                "- check the autogenerated changelog\n"
            ),
            ForgejoProject(flexmock(), flexmock(), flexmock()),
            id="forgejo",
        ),
        pytest.param(
            (
                "Upstream tag: _\nUpstream commit: _\n"
                "\nWhen this PR is merged:\n"
                "- Packit will **NOT** automatically build the package in Koji\n"
                "- Packit will **NOT** automatically create a Bodhi update\n"
                f"{SYNC_RELEASE_PR_STALE_CONFIG_NOTE}"
                "\n---\n\n"
                "**Warning:** Packit uses force push when updating this pull request. "
                "If a new upstream release is synced, any changes you push to this branch "
                "will be overwritten.\n\n"
                "If you need to do any change in this pull request, you can clone Packit's fork "
                "and push directly to the source branch of this PR (provided you have "
                "commit access "
                "to this repository):\n"
                "```\n"
                "git clone ssh://$YOUR_USER@pkgs.fedoraproject.org/forks/packit/rpms/package.git\n"
                "cd package\n"
                "git checkout _-update\n"
                "git push origin _-update\n"
                "```\n"
                "\n---\n\n"
                "Alternatively, if you already have the package repository cloned, "
                "you can just fetch the Packit's fork:\n"
                "```\n"
                "cd package\n"
                "git remote add packit ssh://$YOUR_USER@pkgs.fedoraproject.org/forks/packit/rpms/package.git\n"
                "git fetch packit refs/heads/_-update\n"
                "git checkout _-update\n"
                "git push packit _-update\n"
                "```\n\n---\n\n"
                "If you have the `koji_build` job configured as well, make sure to configure "
                "the `allowed_pr_authors` and/or `allowed_committers` (see [the docs]"
                "(https://packit.dev/docs/configuration/downstream/koji_build#"
                "optional-parameters)) "
                "since by default, Packit reacts only to its own PRs.\n"
                "\n---\n\n"
                "Before pushing builds/updates, please remember to check the new "
                "version against the "
                "[packaging guidelines](https://docs.fedoraproject.org/en-US/packaging-guidelines/).\n\n"
                "For example, please:\n\n"
                "- check that the new sources only contain permissible content\n"
                "- check that the license of the new version has not changed\n"
                "- check for any API/ABI and other changes that may break dependent packages\n"
                "- check the autogenerated changelog\n"
            ),
            PagureProject(flexmock(), flexmock(), flexmock(read_only=True)),
            id="pagure",
        ),
        pytest.param(
            (
                "Upstream tag: _\nUpstream commit: _\n"
                "\nWhen this PR is merged:\n"
                "- Packit will **NOT** automatically build the package in Koji\n"
                "- Packit will **NOT** automatically create a Bodhi update\n"
                f"{SYNC_RELEASE_PR_STALE_CONFIG_NOTE}"
                "\n---\n\n"
                "**Warning:** Packit uses force push when updating this pull request. "
                "If a new upstream release is synced, any changes you push to this branch "
                "will be overwritten.\n\n"
                "If you need to do any change in this pull request, follow "
                "the instructions under `Code -> Check out branch` in the right sidebar.\n"
                "\n---\n\n"
                "Before pushing builds/updates, please remember to check the new "
                "version against the "
                "[packaging guidelines](https://docs.fedoraproject.org/en-US/packaging-guidelines/).\n\n"
                "For example, please:\n\n"
                "- check that the new sources only contain permissible content\n"
                "- check that the license of the new version has not changed\n"
                "- check for any API/ABI and other changes that may break dependent packages\n"
                "- check the autogenerated changelog\n"
            ),
            GitlabProject(flexmock(), flexmock(), flexmock(read_only=True)),
            id="gitlab",
        ),
    ],
)
def test_sync_release_check_pr_instructions(api_mock, pr_description, project):
    api_mock.dg.local_project.git_project = project
    flexmock(project).should_receive("default_branch").and_return("rawhide")

    flexmock(PatchGenerator).should_receive("undo_identical")
    api_mock.up.should_receive("get_specfile_version").and_return("0")
    api_mock.up.should_receive("specfile").and_return(
        flexmock().should_receive("reload").mock(),
    )
    api_mock.up.package_config.should_receive("get_base_env").and_return({})
    api_mock.dg.should_receive("get_specfile_version").and_return("0")
    api_mock.dg.should_receive("specfile").and_return(
        flexmock().should_receive("reload").mock(),
    )
    api_mock.should_receive("push_and_create_pr").with_args(
        pr_title=str,
        pr_description=pr_description,
        git_branch=str,
        repo=DistGit,
        sync_acls=False,
    ).and_return(flexmock())
    api_mock.sync_release(
        versions=["1.1"],
        dist_git_branch="_",
        add_pr_instructions=True,
    )


def test_sync_release_pr_instructions_contain_force_push_warning():
    """The force-push warning constant should contain the expected text."""
    assert "force push" in SYNC_RELEASE_PR_FORCE_PUSH_WARNING.lower()
    assert "overwritten" in SYNC_RELEASE_PR_FORCE_PUSH_WARNING.lower()


def test_sync_release_downgrade(api_mock):
    flexmock(PatchGenerator).should_receive("undo_identical")
    api_mock.up.should_receive("get_specfile_version").and_return("0")
    api_mock.up.should_receive("specfile").and_return(
        flexmock().should_receive("reload").mock(),
    )
    api_mock.up.package_config.should_receive("get_base_env").and_return({})
    api_mock.dg.should_receive("get_specfile_version").and_return("1.1")
    with pytest.raises(ReleaseSkippedPackitException):
        api_mock.sync_release(
            versions=["1.0"],
            dist_git_branch="_",
            add_pr_instructions=True,
        )


@pytest.mark.parametrize(
    "resolved_bugs, result",
    [
        pytest.param(
            ["rhbz#123"],
            "- Resolves: rhbz#123\n\nUpstream tag: 1.0.0\nUpstream commit: _\n"
            "\nCommit authored by Packit automation (https://packit.dev/)\n",
        ),
        pytest.param(
            ["rhbz#123", "rhbz#222"],
            (
                "- Resolves: rhbz#123\n- Resolves: rhbz#222\n\n"
                "Upstream tag: 1.0.0\nUpstream commit: _\n"
                "\nCommit authored by Packit automation (https://packit.dev/)\n"
            ),
        ),
        pytest.param(
            None,
            "Upstream tag: 1.0.0\nUpstream commit: _\n"
            "\nCommit authored by Packit automation (https://packit.dev/)\n",
        ),
    ],
)
def test_get_default_commit_description(api_mock, resolved_bugs, result):
    assert (
        api_mock.get_default_commit_description("1.0.0", resolved_bugs=resolved_bugs)
        == result
    )


@pytest.mark.parametrize(
    "tag_link, commit_link, project_id, resolved_bugs, result",
    [
        pytest.param(
            "",
            "",
            None,
            None,
            "Upstream tag: 1.0.0\nUpstream commit: _\n"
            "\nWhen this PR is merged:\n"
            "- Packit will **NOT** automatically build the package in Koji\n"
            "- Packit will **NOT** automatically create a Bodhi update\n"
            + SYNC_RELEASE_PR_STALE_CONFIG_NOTE,
        ),
        pytest.param(
            "tag-link",
            "",
            None,
            None,
            "Upstream tag: [1.0.0](tag-link)\nUpstream commit: _\n"
            "\nWhen this PR is merged:\n"
            "- Packit will **NOT** automatically build the package in Koji\n"
            "- Packit will **NOT** automatically create a Bodhi update\n"
            + SYNC_RELEASE_PR_STALE_CONFIG_NOTE,
        ),
        pytest.param(
            "tag-link",
            "commit-link",
            None,
            None,
            "Upstream tag: [1.0.0](tag-link)\nUpstream commit: [_](commit-link)\n"
            "\nWhen this PR is merged:\n"
            "- Packit will **NOT** automatically build the package in Koji\n"
            "- Packit will **NOT** automatically create a Bodhi update\n"
            + SYNC_RELEASE_PR_STALE_CONFIG_NOTE,
        ),
        pytest.param(
            "tag-link",
            "",
            None,
            None,
            "Upstream tag: [1.0.0](tag-link)\n"
            "Upstream commit: _\n"
            "\nWhen this PR is merged:\n"
            "- Packit will **NOT** automatically build the package in Koji\n"
            "- Packit will **NOT** automatically create a Bodhi update\n"
            + SYNC_RELEASE_PR_STALE_CONFIG_NOTE,
        ),
        pytest.param(
            "tag-link",
            "commit-link",
            None,
            None,
            "Upstream tag: [1.0.0](tag-link)\n"
            "Upstream commit: [_](commit-link)\n"
            "\nWhen this PR is merged:\n"
            "- Packit will **NOT** automatically build the package in Koji\n"
            "- Packit will **NOT** automatically create a Bodhi update\n"
            + SYNC_RELEASE_PR_STALE_CONFIG_NOTE,
        ),
        pytest.param(
            "tag-link",
            "commit-link",
            12345,
            None,
            "Upstream tag: [1.0.0](tag-link)\n"
            "Upstream commit: [_](commit-link)\n"
            "Release monitoring project: [12345](https://release-monitoring.org/project/12345)\n"
            "\nWhen this PR is merged:\n"
            "- Packit will **NOT** automatically build the package in Koji\n"
            "- Packit will **NOT** automatically create a Bodhi update\n"
            + SYNC_RELEASE_PR_STALE_CONFIG_NOTE,
        ),
        pytest.param(
            "tag-link",
            "commit-link",
            12345,
            ["rhbz#1234"],
            "Upstream tag: [1.0.0](tag-link)\n"
            "Upstream commit: [_](commit-link)\n"
            "Release monitoring project: [12345](https://release-monitoring.org/project/12345)\n"
            "Resolves: [rhbz#1234](https://bugzilla.redhat.com/show_bug.cgi?id=1234)\n"
            "\nWhen this PR is merged:\n"
            "- Packit will **NOT** automatically build the package in Koji\n"
            "- Packit will **NOT** automatically create a Bodhi update\n"
            + SYNC_RELEASE_PR_STALE_CONFIG_NOTE,
        ),
        pytest.param(
            "tag-link",
            "commit-link",
            12345,
            ["rhbz#not-a-number"],
            "Upstream tag: [1.0.0](tag-link)\n"
            "Upstream commit: [_](commit-link)\n"
            "Release monitoring project: [12345](https://release-monitoring.org/project/12345)\n"
            "Resolves: rhbz#not-a-number\n"
            "\nWhen this PR is merged:\n"
            "- Packit will **NOT** automatically build the package in Koji\n"
            "- Packit will **NOT** automatically create a Bodhi update\n"
            + SYNC_RELEASE_PR_STALE_CONFIG_NOTE,
        ),
    ],
)
def test_get_pr_description(
    api_mock,
    tag_link,
    commit_link,
    project_id,
    resolved_bugs,
    result,
):
    flexmock(api).should_receive("get_tag_link").and_return(tag_link)
    flexmock(api).should_receive("get_commit_link").and_return(commit_link)
    assert (
        api_mock.get_pr_description(
            "1.0.0",
            release_monitoring_project_id=project_id,
            resolved_bugs=resolved_bugs,
        )
        == result
    )


def test_get_pr_description_with_jobs(config_mock, upstream_mock, distgit_mock):
    """Test that automatic steps info reflects configured jobs correctly."""

    def make_job(job_type):
        return JobConfig(
            type=job_type,
            trigger=JobConfigTriggerType.commit,
            packages={"pkg": CommonPackageConfig(dist_git_branches=["f32"])},
        )

    jobs = [
        make_job(JobType.koji_build),
        make_job(JobType.bodhi_update),
    ]
    api = PackitAPI(config=config_mock, package_config=flexmock(pkg_tool=None))
    api._up = upstream_mock
    api._dg = distgit_mock
    _mock_post_merge_jobs(api, jobs)

    flexmock(packit_api).should_receive("get_tag_link").and_return("tag-link")
    flexmock(packit_api).should_receive("get_commit_link").and_return("commit-link")

    result = api.get_pr_description("1.0.0", dist_git_branch="f32")
    assert "When this PR is merged:" in result
    assert "- Packit will **automatically** build the package in Koji" in result
    assert "- Packit will **automatically** create a Bodhi update" in result
    assert "**NOT** automatically" not in result


def _make_filter_job(
    job_type,
    trigger=JobConfigTriggerType.commit,
    dist_git_branches=None,
    manual_trigger=False,
    labels=None,
    allowed_pr_authors=None,
    allowed_builders=None,
    label_present=None,
    label_absent=None,
    scratch=None,
    actions=None,
    sidetag_group=None,
    dependencies=None,
):
    pkg_kwargs = {}
    if scratch is not None:
        pkg_kwargs["scratch"] = scratch
    if actions is not None:
        pkg_kwargs["actions"] = actions
    if label_present or label_absent:
        pkg_kwargs["require"] = RequirementsConfig(
            label=LabelRequirementsConfig(present=label_present, absent=label_absent),
        )
    if allowed_builders is not None:
        pkg_kwargs["allowed_builders"] = allowed_builders
    if dist_git_branches is not None:
        pkg_kwargs["dist_git_branches"] = dist_git_branches
    if allowed_pr_authors is not None:
        pkg_kwargs["allowed_pr_authors"] = allowed_pr_authors

    return JobConfig(
        type=job_type,
        trigger=trigger,
        packages={"pkg": CommonPackageConfig(**pkg_kwargs)},
        manual_trigger=manual_trigger,
        labels=labels,
        sidetag_group=sidetag_group,
        dependencies=dependencies,
    )


@pytest.mark.parametrize(
    "jobs, target_branch, fas_user, expected_koji, expected_bodhi",
    (
        pytest.param(
            [
                _make_filter_job(JobType.koji_build, dist_git_branches=["f32"]),
                _make_filter_job(JobType.bodhi_update, dist_git_branches=["f32"]),
            ],
            "f32",
            "packit",
            True,
            True,
            id="standard branch match - both run",
        ),
        pytest.param(
            [
                _make_filter_job(
                    JobType.koji_build,
                    dist_git_branches=["rawhide"],
                    manual_trigger=True,
                ),
                _make_filter_job(
                    JobType.bodhi_update,
                    dist_git_branches=["rawhide"],
                    manual_trigger=True,
                ),
            ],
            "rawhide",
            "packit",
            False,
            False,
            id="manual_trigger - neither runs",
        ),
        pytest.param(
            [
                _make_filter_job(JobType.koji_build, dist_git_branches=["rawhide"]),
                _make_filter_job(JobType.bodhi_update, dist_git_branches=["rawhide"]),
            ],
            "f32",
            "packit",
            False,
            False,
            id="branch mismatch - neither runs",
        ),
        pytest.param(
            [
                _make_filter_job(JobType.koji_build, dist_git_branches=["fedora-all"]),
                _make_filter_job(JobType.bodhi_update, dist_git_branches=["rawhide"]),
            ],
            "f32",
            "packit",
            True,
            False,
            id="dist-git alias match - koji runs",
        ),
        pytest.param(
            [
                _make_filter_job(
                    JobType.koji_build,
                    dist_git_branches=["rawhide"],
                    allowed_pr_authors=["other-user"],
                ),
                _make_filter_job(
                    JobType.bodhi_update,
                    dist_git_branches=["rawhide"],
                    allowed_pr_authors=["other-user"],
                ),
            ],
            "rawhide",
            "packit",
            False,
            False,
            id="author restriction - neither runs",
        ),
        pytest.param(
            [
                _make_filter_job(
                    JobType.koji_build,
                    dist_git_branches=["f32"],
                    label_present=["needs-ci"],
                ),
                _make_filter_job(
                    JobType.bodhi_update,
                    dist_git_branches=["f32"],
                    label_present=["needs-ci"],
                ),
            ],
            "f32",
            "packit",
            True,
            True,
            id="required labels - both run (Koji only if labels are present)",
        ),
        pytest.param(
            [
                _make_filter_job(JobType.bodhi_update, dist_git_branches=["rawhide"]),
            ],
            "rawhide",
            "packit",
            False,
            False,
            id="bodhi without koji - neither runs",
        ),
        pytest.param(
            [
                _make_filter_job(JobType.koji_build, dist_git_branches=["fedora-all"]),
                _make_filter_job(JobType.bodhi_update),
            ],
            "f32",
            "packit",
            True,
            True,
            id="bodhi defaults to fedora-stable branches",
        ),
        pytest.param(
            [
                _make_filter_job(JobType.koji_build, dist_git_branches=["rawhide"]),
                _make_filter_job(
                    JobType.bodhi_update,
                    dist_git_branches=["rawhide"],
                    allowed_builders=["other-user"],
                ),
            ],
            "rawhide",
            "packit",
            True,
            False,
            id="bodhi allowed_builders without our user - bodhi does not run",
        ),
        pytest.param(
            [
                _make_filter_job(
                    JobType.koji_build,
                    dist_git_branches=["rawhide"],
                    allowed_pr_authors=["other-user"],
                ),
                _make_filter_job(
                    JobType.bodhi_update,
                    dist_git_branches=["rawhide"],
                    allowed_builders=["packit"],
                ),
            ],
            "rawhide",
            "packit",
            False,
            False,
            id="allowed_pr_authors blocks Koji, so Bodhi does not run either",
        ),
        pytest.param(
            [
                _make_filter_job(JobType.koji_build, dist_git_branches=["rawhide"]),
                _make_filter_job(
                    JobType.bodhi_update,
                    trigger=JobConfigTriggerType.release,
                    dist_git_branches=["rawhide"],
                ),
            ],
            "rawhide",
            "packit",
            True,
            False,
            id="bodhi with release trigger - bodhi does not run",
        ),
        pytest.param(
            [
                _make_filter_job(JobType.koji_build, dist_git_branches=["rawhide"]),
                _make_filter_job(
                    JobType.bodhi_update,
                    trigger=JobConfigTriggerType.koji_build,
                    dist_git_branches=["rawhide"],
                ),
            ],
            "rawhide",
            "packit",
            True,
            False,
            id="bodhi with koji_build (sidetag) trigger - bodhi does not run",
        ),
        pytest.param(
            [
                _make_filter_job(
                    JobType.koji_build,
                    dist_git_branches=["rawhide"],
                    scratch=True,
                ),
                _make_filter_job(JobType.bodhi_update, dist_git_branches=["rawhide"]),
            ],
            "rawhide",
            "packit",
            True,
            False,
            id="only scratch koji builds - bodhi does not run",
        ),
        pytest.param(
            [
                _make_filter_job(
                    JobType.koji_build,
                    dist_git_branches=["f32"],
                    scratch=True,
                ),
                _make_filter_job(JobType.koji_build, dist_git_branches=["f32"]),
                _make_filter_job(JobType.bodhi_update, dist_git_branches=["f32"]),
            ],
            "f32",
            "packit",
            True,
            True,
            id="scratch and non-scratch koji builds - both run",
        ),
        pytest.param(
            [
                _make_filter_job(
                    JobType.koji_build,
                    dist_git_branches=["rawhide"],
                    allowed_pr_authors=["packit"],
                ),
            ],
            None,
            None,
            False,
            False,
            id="no FAS user - restricted Koji job does not run",
        ),
        # No dist_git_branches: Koji defaults to rawhide, Bodhi to fedora-stable
        pytest.param(
            [
                _make_filter_job(JobType.koji_build),
                _make_filter_job(JobType.bodhi_update),
            ],
            "rawhide",
            "packit",
            True,
            False,
            id="unspecified branches on rawhide - only koji runs",
        ),
        pytest.param(
            [
                _make_filter_job(JobType.koji_build),
                _make_filter_job(JobType.bodhi_update),
            ],
            "f32",
            "packit",
            False,
            False,
            id="unspecified branches on f32 - koji does not run",
        ),
        pytest.param(
            [
                _make_filter_job(JobType.koji_build, dist_git_branches=["f32"]),
                _make_filter_job(JobType.bodhi_update),
            ],
            "f32",
            "packit",
            True,
            True,
            id="bodhi without branches runs on stable branch",
        ),
        pytest.param(
            [
                _make_filter_job(
                    JobType.koji_build,
                    dist_git_branches=["rawhide"],
                    allowed_pr_authors=[],
                ),
            ],
            "rawhide",
            "packit",
            False,
            False,
            id="empty allowed_pr_authors - koji does not run",
        ),
        pytest.param(
            [
                _make_filter_job(
                    JobType.koji_build,
                    dist_git_branches=["rawhide"],
                    labels=["not-a-requirement"],
                ),
            ],
            "rawhide",
            "packit",
            True,
            False,
            id="job labels (not require.label) do not gate koji",
        ),
        pytest.param(
            [
                _make_filter_job(
                    JobType.koji_build,
                    trigger=JobConfigTriggerType.pull_request,
                    dist_git_branches=["rawhide"],
                ),
            ],
            "rawhide",
            "packit",
            False,
            False,
            id="koji with PR trigger - does not run on merge",
        ),
    ),
)
def test_get_pr_description_job_filters(
    config_mock,
    upstream_mock,
    distgit_mock,
    jobs,
    target_branch,
    fas_user,
    expected_koji,
    expected_bodhi,
):
    config_mock.fas_user = fas_user
    api = PackitAPI(config=config_mock, package_config=flexmock(pkg_tool=None))
    api._up = upstream_mock
    api._dg = distgit_mock
    _mock_post_merge_jobs(api, jobs)

    flexmock(packit_api).should_receive("get_tag_link").and_return("tag-link")
    flexmock(packit_api).should_receive("get_commit_link").and_return("commit-link")

    result = api.get_pr_description("1.0.0", dist_git_branch=target_branch)

    koji_msg = (
        "- Packit will **automatically** build the package in Koji"
        if expected_koji
        else "- Packit will **NOT** automatically build the package in Koji"
    )
    bodhi_msg = (
        "- Packit will **automatically** create a Bodhi update"
        if expected_bodhi
        else "- Packit will **NOT** automatically create a Bodhi update"
    )
    assert koji_msg in result
    assert bodhi_msg in result
    assert SYNC_RELEASE_PR_STALE_CONFIG_NOTE in result


def _mock_post_merge_jobs(api, jobs):
    """Mock the jobs in the config of the default dist-git branch."""
    flexmock(api).should_receive("_get_post_merge_package_config").and_return(
        flexmock(get_job_views=lambda: jobs),
    )


def _description_with_jobs(config_mock, upstream_mock, distgit_mock, jobs):
    api = PackitAPI(config=config_mock, package_config=flexmock(pkg_tool=None))
    api._up = upstream_mock
    api._dg = distgit_mock
    _mock_post_merge_jobs(api, jobs)
    flexmock(packit_api).should_receive("get_tag_link").and_return("tag-link")
    flexmock(packit_api).should_receive("get_commit_link").and_return("commit-link")
    return api


def test_get_pr_description_koji_labels(config_mock, upstream_mock, distgit_mock):
    jobs = [
        _make_filter_job(
            JobType.koji_build,
            dist_git_branches=["rawhide"],
            label_present=["label1", "label2"],
        ),
    ]
    api = _description_with_jobs(
        config_mock,
        upstream_mock,
        distgit_mock,
        jobs,
    )
    result = api.get_pr_description("1.0.0", dist_git_branch="rawhide")
    assert (
        "- Packit will **automatically** build the package in Koji "
        "if any of the labels `label1`, `label2` is present on this PR"
    ) in result


def test_get_pr_description_koji_labels_and_unlabeled(
    config_mock,
    upstream_mock,
    distgit_mock,
):
    jobs = [
        _make_filter_job(
            JobType.koji_build,
            dist_git_branches=["f32"],
            label_present=["label1"],
        ),
        _make_filter_job(JobType.koji_build, dist_git_branches=["f32"]),
        _make_filter_job(JobType.bodhi_update, dist_git_branches=["f32"]),
    ]
    api = _description_with_jobs(
        config_mock,
        upstream_mock,
        distgit_mock,
        jobs,
    )
    result = api.get_pr_description("1.0.0", dist_git_branch="f32")
    assert "- Packit will **automatically** build the package in Koji\n" in result
    assert "- Packit will **automatically** create a Bodhi update\n" in result
    assert "labels" not in result


def test_get_pr_description_bodhi_after_labeled_koji(
    config_mock,
    upstream_mock,
    distgit_mock,
):
    jobs = [
        _make_filter_job(
            JobType.koji_build,
            dist_git_branches=["f32"],
            label_present=["a"],
        ),
        _make_filter_job(
            JobType.koji_build,
            dist_git_branches=["f32"],
            label_present=["b"],
            label_absent=["c", "d"],
        ),
        _make_filter_job(JobType.bodhi_update, dist_git_branches=["f32"]),
    ]
    api = _description_with_jobs(
        config_mock,
        upstream_mock,
        distgit_mock,
        jobs,
    )
    result = api.get_pr_description("1.0.0", dist_git_branch="f32")
    assert (
        "if label `a` is present on this PR or label `b` "
        "is present and none of the labels `c`, `d` is present on this PR"
    ) in result
    assert (
        "- Packit will **automatically** create a Bodhi update (after the Koji build)"
        in result
    )


def test_get_pr_description_koji_labels_absent(
    config_mock,
    upstream_mock,
    distgit_mock,
):
    jobs = [
        _make_filter_job(
            JobType.koji_build,
            dist_git_branches=["rawhide"],
            label_absent=["skip-build"],
        ),
    ]
    api = _description_with_jobs(
        config_mock,
        upstream_mock,
        distgit_mock,
        jobs,
    )
    result = api.get_pr_description("1.0.0", dist_git_branch="rawhide")
    assert (
        "- Packit will **automatically** build the package in Koji "
        "if label `skip-build` is not present on this PR"
    ) in result


def test_get_pr_description_koji_scratch_only(config_mock, upstream_mock, distgit_mock):
    jobs = [
        _make_filter_job(
            JobType.koji_build,
            dist_git_branches=["rawhide"],
            scratch=True,
        ),
        _make_filter_job(JobType.bodhi_update, dist_git_branches=["rawhide"]),
    ]
    api = _description_with_jobs(
        config_mock,
        upstream_mock,
        distgit_mock,
        jobs,
    )
    result = api.get_pr_description("1.0.0", dist_git_branch="rawhide")
    assert (
        "- Packit will **automatically** build the package in Koji (scratch build)\n"
        in result
    )
    assert "- Packit will **NOT** automatically create a Bodhi update" in result


@pytest.mark.parametrize(
    "changed_files, expected_will_run",
    (
        pytest.param(["sources"], False, id="spec file not changed"),
        pytest.param(["foo.spec", "sources"], True, id="spec file changed"),
        pytest.param([], True, id="changes unknown"),
    ),
)
def test_get_pr_description_spec_file_change(
    config_mock,
    upstream_mock,
    distgit_mock,
    changed_files,
    expected_will_run,
):
    jobs = [
        _make_filter_job(JobType.koji_build, dist_git_branches=["f32"]),
        _make_filter_job(JobType.bodhi_update, dist_git_branches=["f32"]),
    ]
    api = _description_with_jobs(
        config_mock,
        upstream_mock,
        distgit_mock,
        jobs,
    )
    flexmock(packit_api).should_receive("get_commit_diff").and_return(
        [flexmock(a_path=path, b_path=path) for path in changed_files],
    )
    result = api.get_pr_description("1.0.0", dist_git_branch="f32")
    verb = (
        "will **automatically**" if expected_will_run else "will **NOT** automatically"
    )
    assert f"- Packit {verb} build the package in Koji\n" in result
    assert f"- Packit {verb} create a Bodhi update\n" in result


@pytest.mark.parametrize(
    "allowed",
    (
        pytest.param(["@my-sig"], id="group"),
        pytest.param(["all_committers"], id="all_committers alias"),
        pytest.param(["all_admins"], id="all_admins alias"),
    ),
)
def test_get_pr_description_unexpanded_groups(
    config_mock,
    upstream_mock,
    distgit_mock,
    allowed,
):
    config_mock.fas_user = "packit"
    jobs = [
        _make_filter_job(
            JobType.koji_build,
            dist_git_branches=["f32"],
            allowed_pr_authors=allowed,
        ),
        _make_filter_job(
            JobType.bodhi_update,
            dist_git_branches=["f32"],
            allowed_builders=allowed,
        ),
    ]
    api = _description_with_jobs(
        config_mock,
        upstream_mock,
        distgit_mock,
        jobs,
    )
    result = api.get_pr_description("1.0.0", dist_git_branch="f32")
    assert (
        "- Packit **may** automatically build the package in Koji if Packit's "
        "account is covered by a group or alias configured in "
        "`allowed_pr_authors`\n"
    ) in result
    assert (
        "- Packit **may** automatically create a Bodhi update (after the Koji build) "
        "if Packit's account is covered by a group or alias configured in "
        "`allowed_builders`\n"
    ) in result


def test_get_pr_description_explicit_user_and_group(
    config_mock,
    upstream_mock,
    distgit_mock,
):
    """Our account listed explicitly next to a group: the steps will run."""
    config_mock.fas_user = "packit"
    jobs = [
        _make_filter_job(
            JobType.koji_build,
            dist_git_branches=["f32"],
            allowed_pr_authors=["packit", "@my-sig"],
        ),
        _make_filter_job(
            JobType.bodhi_update,
            dist_git_branches=["f32"],
            allowed_builders=["packit", "@my-sig"],
        ),
    ]
    api = _description_with_jobs(
        config_mock,
        upstream_mock,
        distgit_mock,
        jobs,
    )
    result = api.get_pr_description("1.0.0", dist_git_branch="f32")
    assert "- Packit will **automatically** build the package in Koji\n" in result
    assert "- Packit will **automatically** create a Bodhi update\n" in result


def test_get_pr_description_bodhi_after_uncertain_koji(
    config_mock,
    upstream_mock,
    distgit_mock,
):
    """Bodhi update depends on a Koji build that may not run."""
    config_mock.fas_user = "packit"
    jobs = [
        _make_filter_job(
            JobType.koji_build,
            dist_git_branches=["f32"],
            allowed_pr_authors=["@my-sig"],
        ),
        _make_filter_job(JobType.bodhi_update, dist_git_branches=["f32"]),
    ]
    api = _description_with_jobs(
        config_mock,
        upstream_mock,
        distgit_mock,
        jobs,
    )
    result = api.get_pr_description("1.0.0", dist_git_branch="f32")
    assert (
        "- Packit **may** automatically create a Bodhi update (after the Koji build)\n"
    ) in result


def test_get_pr_description_bodhi_after_conditional_non_scratch_koji(
    config_mock,
    upstream_mock,
    distgit_mock,
):
    """An unconditional scratch build must not hide the non-scratch condition."""
    jobs = [
        _make_filter_job(
            JobType.koji_build,
            dist_git_branches=["f32"],
            scratch=True,
        ),
        _make_filter_job(
            JobType.koji_build,
            dist_git_branches=["f32"],
            label_present=["ready"],
        ),
        _make_filter_job(JobType.bodhi_update, dist_git_branches=["f32"]),
    ]
    api = _description_with_jobs(
        config_mock,
        upstream_mock,
        distgit_mock,
        jobs,
    )
    result = api.get_pr_description("1.0.0", dist_git_branch="f32")
    assert (
        "- Packit will **automatically** build the package in Koji (scratch build)\n"
        "- Packit will **automatically** build the package in Koji (non-scratch) "
        "if label `ready` is present on this PR\n"
        "- Packit will **automatically** create a Bodhi update (after that "
        "non-scratch Koji build)\n"
    ) in result


def test_get_pr_description_no_bodhi_job_conditional_koji(
    config_mock,
    upstream_mock,
    distgit_mock,
):
    """A Bodhi update which won't run is not described as following the build."""
    jobs = [
        _make_filter_job(
            JobType.koji_build,
            dist_git_branches=["f32"],
            label_present=["ready"],
        ),
    ]
    api = _description_with_jobs(config_mock, upstream_mock, distgit_mock, jobs)
    result = api.get_pr_description("1.0.0", dist_git_branch="f32")
    assert "- Packit will **NOT** automatically create a Bodhi update\n" in result


@pytest.mark.parametrize(
    "target_branch, changed_files, expected_note",
    (
        pytest.param(
            "rawhide",
            {".packit.yaml", "pkg.spec"},
            SYNC_RELEASE_PR_CHANGED_CONFIG_NOTE,
            id="default branch, config changed",
        ),
        pytest.param(
            "rawhide",
            {"pkg.spec"},
            SYNC_RELEASE_PR_STALE_CONFIG_NOTE,
            id="default branch, config not changed",
        ),
        pytest.param(
            "f42",
            {"packit.yaml", "pkg.spec"},
            SYNC_RELEASE_PR_STALE_CONFIG_NOTE,
            id="other branch, config changed",
        ),
        pytest.param(
            "rawhide",
            None,
            SYNC_RELEASE_PR_UNKNOWN_CONFIG_CHANGE_NOTE,
            id="changes unknown",
        ),
        pytest.param(
            "rawhide",
            set(),
            SYNC_RELEASE_PR_UNKNOWN_CONFIG_CHANGE_NOTE,
            id="no changes (merge commit)",
        ),
        pytest.param(
            "f42",
            None,
            SYNC_RELEASE_PR_STALE_CONFIG_NOTE,
            id="other branch, changes unknown",
        ),
        pytest.param(
            "rawhide",
            {"sub/.packit.yaml", "pkg.spec"},
            SYNC_RELEASE_PR_STALE_CONFIG_NOTE,
            id="config in subdirectory is not loaded",
        ),
        pytest.param(
            "rawhide",
            {".packit.yaml", "packit.yaml"},
            SYNC_RELEASE_PR_CHANGED_CONFIG_NOTE,
            id="config renamed",
        ),
    ),
)
def test_get_pr_description_config_note(
    config_mock,
    upstream_mock,
    distgit_mock,
    target_branch,
    changed_files,
    expected_note,
):
    jobs = [_make_filter_job(JobType.koji_build, dist_git_branches=["fedora-all"])]
    api = _description_with_jobs(
        config_mock,
        upstream_mock,
        distgit_mock,
        jobs,
    )
    flexmock(api).should_receive("_get_pr_changed_files").and_return(changed_files)
    result = api.get_pr_description("1.0.0", dist_git_branch=target_branch)
    assert result.endswith(expected_note)
    for note in (
        SYNC_RELEASE_PR_STALE_CONFIG_NOTE,
        SYNC_RELEASE_PR_CHANGED_CONFIG_NOTE,
        SYNC_RELEASE_PR_UNKNOWN_CONFIG_CHANGE_NOTE,
    ):
        assert (note in result) == (note == expected_note)


def test_get_pr_description_staging_only_job(config_mock, upstream_mock, distgit_mock):
    """Jobs run only by the staging instance are still reported."""
    job = JobConfig(
        type=JobType.koji_build,
        trigger=JobConfigTriggerType.commit,
        packages={
            "pkg": CommonPackageConfig(
                dist_git_branches=["rawhide"],
                packit_instances=[Deployment.stg],
            ),
        },
    )
    api = _description_with_jobs(config_mock, upstream_mock, distgit_mock, [job])
    result = api.get_pr_description("1.0.0", dist_git_branch="rawhide")
    assert "- Packit will **automatically** build the package in Koji\n" in result


def test_get_pr_description_changes_unreadable(
    config_mock,
    upstream_mock,
    distgit_mock,
):
    """If the PR changes can't be read, Koji build is not ruled out."""
    jobs = [_make_filter_job(JobType.koji_build, dist_git_branches=["rawhide"])]
    api = _description_with_jobs(
        config_mock,
        upstream_mock,
        distgit_mock,
        jobs,
    )
    flexmock(packit_api).should_receive("get_commit_diff").and_raise(
        git.GitError("broken"),
    )
    result = api.get_pr_description("1.0.0", dist_git_branch="rawhide")
    assert "- Packit will **automatically** build the package in Koji\n" in result
    assert result.endswith(SYNC_RELEASE_PR_UNKNOWN_CONFIG_CHANGE_NOTE)


def test_get_pr_description_unconditional_scratch_and_regular_koji(
    config_mock,
    upstream_mock,
    distgit_mock,
):
    """The builds are not listed separately if the regular one always runs."""
    jobs = [
        _make_filter_job(
            JobType.koji_build,
            dist_git_branches=["f32"],
            scratch=True,
        ),
        _make_filter_job(JobType.koji_build, dist_git_branches=["f32"]),
        _make_filter_job(JobType.bodhi_update, dist_git_branches=["f32"]),
    ]
    api = _description_with_jobs(config_mock, upstream_mock, distgit_mock, jobs)
    result = api.get_pr_description("1.0.0", dist_git_branch="f32")
    assert (
        "- Packit will **automatically** build the package in Koji\n"
        "- Packit will **automatically** create a Bodhi update\n"
    ) in result


@pytest.mark.parametrize(
    "target_branch, expected_bodhi_step",
    (
        pytest.param(
            "rawhide",
            SYNC_RELEASE_PR_RAWHIDE_BODHI_STEP,
            id="rawhide - Fedora creates the update",
        ),
        pytest.param(
            "f32",
            "- Packit will **automatically** create a Bodhi update",
            id="stable branch - Packit creates the update",
        ),
    ),
)
def test_get_pr_description_bodhi_fedora_all(
    config_mock,
    upstream_mock,
    distgit_mock,
    target_branch,
    expected_bodhi_step,
):
    jobs = [
        _make_filter_job(JobType.koji_build, dist_git_branches=["fedora-all"]),
        _make_filter_job(JobType.bodhi_update, dist_git_branches=["fedora-all"]),
    ]
    api = _description_with_jobs(config_mock, upstream_mock, distgit_mock, jobs)
    result = api.get_pr_description("1.0.0", dist_git_branch=target_branch)
    assert "- Packit will **automatically** build the package in Koji\n" in result
    assert f"{expected_bodhi_step}\n" in result


def test_get_pr_description_non_fedora_dist_git(
    config_mock,
    upstream_mock,
    distgit_mock,
):
    """Koji builds and Bodhi updates are not described outside Fedora."""
    jobs = [_make_filter_job(JobType.koji_build, dist_git_branches=["fedora-all"])]
    api = _description_with_jobs(config_mock, upstream_mock, distgit_mock, jobs)
    api.package_config = flexmock(pkg_tool="centpkg")
    flexmock(api).should_receive("_get_automatic_steps_info").never()
    result = api.get_pr_description("1.0.0", dist_git_branch="c10s")
    assert "When this PR is merged" not in result
    assert SYNC_RELEASE_PR_UNKNOWN_STEPS_NOTE not in result


def test_get_pr_description_sidetag_dependencies(
    config_mock,
    upstream_mock,
    distgit_mock,
):
    jobs = [
        _make_filter_job(
            JobType.koji_build,
            dist_git_branches=["f32"],
            sidetag_group="group",
            dependencies=["libfoo"],
        ),
        _make_filter_job(JobType.bodhi_update, dist_git_branches=["f32"]),
    ]
    api = _description_with_jobs(config_mock, upstream_mock, distgit_mock, jobs)
    result = api.get_pr_description("1.0.0", dist_git_branch="f32")
    assert (
        "- Packit will **automatically** build the package in Koji if builds of "
        "`libfoo` are tagged into the `group` sidetag group\n"
        "- Packit will **automatically** create a Bodhi update (after the Koji "
        "build)\n"
    ) in result


@pytest.mark.parametrize("failing", ("_get_automatic_steps_info", "get_branches"))
def test_get_pr_description_error_does_not_propagate(
    config_mock,
    upstream_mock,
    distgit_mock,
    failing,
):
    jobs = [_make_filter_job(JobType.koji_build, dist_git_branches=["rawhide"])]
    api = _description_with_jobs(config_mock, upstream_mock, distgit_mock, jobs)
    target = api if failing.startswith("_") else packit_api
    flexmock(target).should_receive(failing).and_raise(PackitException("broken"))
    result = api.get_pr_description("1.0.0", dist_git_branch="rawhide")
    assert result.endswith(SYNC_RELEASE_PR_UNKNOWN_STEPS_NOTE)


def test_get_pr_description_not_in_allowed_users(
    config_mock,
    upstream_mock,
    distgit_mock,
):
    config_mock.fas_user = "packit"
    jobs = [
        _make_filter_job(
            JobType.koji_build,
            dist_git_branches=["rawhide"],
            allowed_pr_authors=["someone"],
        ),
    ]
    api = _description_with_jobs(
        config_mock,
        upstream_mock,
        distgit_mock,
        jobs,
    )
    result = api.get_pr_description("1.0.0", dist_git_branch="rawhide")
    assert "- Packit will **NOT** automatically build the package in Koji" in result


def test_get_pr_description_run_condition(config_mock, upstream_mock, distgit_mock):
    config_mock.fas_user = "packit"
    run_condition = {ActionName.run_condition: ["true"]}
    jobs = [
        _make_filter_job(
            JobType.koji_build,
            dist_git_branches=["f32"],
            label_present=["ready"],
            actions=run_condition,
        ),
        _make_filter_job(
            JobType.bodhi_update,
            dist_git_branches=["f32"],
            actions=run_condition,
        ),
    ]
    api = _description_with_jobs(
        config_mock,
        upstream_mock,
        distgit_mock,
        jobs,
    )
    result = api.get_pr_description("1.0.0", dist_git_branch="f32")
    assert (
        "- Packit will **automatically** build the package in Koji if label "
        "`ready` is present on this PR and the `run-condition` "
        "action succeeds\n"
    ) in result
    assert (
        "- Packit will **automatically** create a Bodhi update (after the Koji build) "
        "if the `run-condition` action succeeds\n"
    ) in result


@pytest.fixture
def api_with_real_dist_git(tmp_path, config_mock):
    """PackitAPI with a real dist-git repository (`get_commit_diff` not mocked)."""
    repo = git.Repo.init(tmp_path)
    with repo.config_writer() as writer:
        writer.set_value("user", "name", "Packit")
        writer.set_value("user", "email", "packit@example.com")
    (tmp_path / "pkg.spec").write_text("Version: 1.0\n")
    (tmp_path / "old-file").write_text("old\n")
    repo.index.add(["pkg.spec", "old-file"])
    repo.index.commit("Initial commit")

    api = PackitAPI(config=config_mock, package_config=flexmock(pkg_tool=None))
    api._dg = flexmock(local_project=flexmock(git_repo=repo))
    return api, repo, tmp_path


def test_get_pr_changed_files_real_commit(api_with_real_dist_git):
    """Modified, added and deleted files are all reported, without None."""
    api, repo, path = api_with_real_dist_git
    (path / "pkg.spec").write_text("Version: 1.1\n")
    (path / "new-file").write_text("new\n")
    repo.index.add(["pkg.spec", "new-file"])
    repo.index.remove(["old-file"], working_tree=True)
    repo.index.commit("Update to 1.1")

    assert api._get_pr_changed_files() == {"pkg.spec", "new-file", "old-file"}


def test_get_pr_changed_files_merge_commit(api_with_real_dist_git):
    """A merge commit gives no changes, which is treated as unknown."""
    api, repo, path = api_with_real_dist_git
    main = repo.active_branch
    feature = repo.create_head("feature")
    feature.checkout()
    (path / "pkg.spec").write_text("Version: 1.1\n")
    repo.index.add(["pkg.spec"])
    feature_commit = repo.index.commit("Update to 1.1")
    main.checkout()
    (path / "sources").write_text("sources\n")
    repo.index.add(["sources"])
    main_commit = repo.index.commit("Add sources")
    repo.index.merge_tree(
        feature_commit,
        base=repo.merge_base(main_commit, feature_commit)[0],
    )
    repo.index.commit(
        "Merge feature",
        parent_commits=(main_commit, feature_commit),
    )

    assert api._get_pr_changed_files() == set()


@pytest.mark.parametrize(
    "current_package, expected",
    (
        pytest.param(
            "pkg1",
            "- Packit will **NOT** automatically build the package in Koji",
            id="only another package's job matches the branch",
        ),
        pytest.param(
            "pkg2",
            "- Packit will **automatically** build the package in Koji",
            id="current package's job matches the branch",
        ),
    ),
)
def test_get_pr_description_multiple_packages_job(
    config_mock,
    upstream_mock,
    distgit_mock,
    current_package,
    expected,
):
    """Only the current package's view of a multi-package job is evaluated."""
    job = JobConfig(
        type=JobType.koji_build,
        trigger=JobConfigTriggerType.commit,
        packages={
            "pkg1": CommonPackageConfig(
                downstream_package_name="pkg1",
                dist_git_branches=["f40"],
            ),
            "pkg2": CommonPackageConfig(
                downstream_package_name="pkg2",
                dist_git_branches=["rawhide"],
            ),
        },
    )
    package_config = PackageConfig(
        packages={
            "pkg1": CommonPackageConfig(downstream_package_name="pkg1"),
            "pkg2": CommonPackageConfig(downstream_package_name="pkg2"),
        },
        jobs=[job],
    )
    api = PackitAPI(
        config=config_mock,
        package_config=flexmock(
            downstream_package_name=current_package,
            pkg_tool=None,
        ),
    )
    api._up = upstream_mock
    api._dg = distgit_mock
    flexmock(api).should_receive("_get_post_merge_package_config").and_return(
        package_config,
    )
    flexmock(packit_api).should_receive("get_tag_link").and_return("tag-link")
    flexmock(packit_api).should_receive("get_commit_link").and_return("commit-link")

    result = api.get_pr_description("1.0.0", dist_git_branch="rawhide")
    assert expected in result


def test_post_merge_config_default_branch_read_from_working_dir(
    config_mock,
    upstream_mock,
    distgit_mock,
):
    """PR into the default branch: the config (with the PR's changes) is read
    from the dist-git working directory, not from upstream."""
    api = PackitAPI(config=config_mock, package_config=flexmock(pkg_tool=None))
    api._up = upstream_mock
    api._dg = distgit_mock
    distgit_mock.local_project.repo_name = "pkg"
    jobs = [_make_filter_job(JobType.koji_build, dist_git_branches=["rawhide"])]
    flexmock(packit_api).should_receive("get_local_package_config").with_args(
        distgit_mock.local_project.working_dir,
        repo_name="pkg",
    ).once().and_return(flexmock(get_job_views=lambda: jobs))
    flexmock(packit_api).should_receive("get_package_config_from_repo").never()
    flexmock(packit_api).should_receive("get_tag_link").and_return("tag-link")
    flexmock(packit_api).should_receive("get_commit_link").and_return("commit-link")

    result = api.get_pr_description("1.0.0", dist_git_branch="rawhide")
    assert "- Packit will **automatically** build the package in Koji" in result


def test_post_merge_config_other_branch_read_from_default_branch(
    config_mock,
    upstream_mock,
    distgit_mock,
):
    """PR into another branch: the config is read from the default branch
    of the dist-git repo, configs in other branches are ignored."""
    api = PackitAPI(config=config_mock, package_config=flexmock(pkg_tool=None))
    api._up = upstream_mock
    api._dg = distgit_mock
    jobs = [_make_filter_job(JobType.koji_build, dist_git_branches=["f43"])]
    flexmock(packit_api).should_receive("get_package_config_from_repo").with_args(
        distgit_mock.local_project.git_project,
        ref="rawhide",
    ).once().and_return(flexmock(get_job_views=lambda: jobs))
    flexmock(packit_api).should_receive("get_local_package_config").never()
    flexmock(packit_api).should_receive("get_tag_link").and_return("tag-link")
    flexmock(packit_api).should_receive("get_commit_link").and_return("commit-link")

    result = api.get_pr_description("1.0.0", dist_git_branch="f43")
    assert "- Packit will **automatically** build the package in Koji" in result


@pytest.mark.parametrize(
    "target_branch, loader",
    (
        pytest.param("rawhide", "get_local_package_config", id="default branch"),
        pytest.param("f43", "get_package_config_from_repo", id="other branch"),
    ),
)
def test_post_merge_config_invalid_or_missing(
    config_mock,
    upstream_mock,
    distgit_mock,
    target_branch,
    loader,
):
    """No valid config in the default branch: Packit won't run any jobs."""
    api = PackitAPI(config=config_mock, package_config=flexmock(pkg_tool=None))
    api._up = upstream_mock
    api._dg = distgit_mock
    flexmock(packit_api).should_receive(loader).and_raise(
        PackitConfigException("broken"),
    )
    flexmock(packit_api).should_receive("get_tag_link").and_return("tag-link")
    flexmock(packit_api).should_receive("get_commit_link").and_return("commit-link")

    result = api.get_pr_description("1.0.0", dist_git_branch=target_branch)
    assert "- Packit will **NOT** automatically build the package in Koji" in result
    assert "- Packit will **NOT** automatically create a Bodhi update" in result


def test_post_merge_config_fetch_fails(config_mock, upstream_mock, distgit_mock):
    """Config could not be retrieved: don't claim anything about the steps."""
    api = PackitAPI(config=config_mock, package_config=flexmock(pkg_tool=None))
    api._up = upstream_mock
    api._dg = distgit_mock
    flexmock(packit_api).should_receive("get_package_config_from_repo").and_raise(
        APIException("API is down"),
    )
    flexmock(packit_api).should_receive("get_tag_link").and_return("tag-link")
    flexmock(packit_api).should_receive("get_commit_link").and_return("commit-link")

    result = api.get_pr_description("1.0.0", dist_git_branch="f43")
    assert SYNC_RELEASE_PR_UNKNOWN_STEPS_NOTE in result
    assert "When this PR is merged:" not in result


@pytest.mark.parametrize(
    "package_config, config, expected_pkg_tool",
    (
        pytest.param(
            flexmock(pkg_tool=None),
            Config(),
            "fedpkg",
            id="default from config",
        ),
        pytest.param(
            flexmock(pkg_tool="rhpkg"),
            Config(),
            "rhpkg",
            id="package-level override",
        ),
        # regression in automated allowlisting
        pytest.param(None, Config(), "fedpkg", id="no package_config given"),
    ),
)
def test_pkg_tool_property(package_config, config, expected_pkg_tool):
    assert PackitAPI(config, package_config).pkg_tool == expected_pkg_tool


@pytest.mark.parametrize(
    "current_version, proposed_version, target_branch, version_update_mask, exp",
    (
        pytest.param(
            "3.10.0",
            "4.0.0",
            "rawhide",
            None,
            True,
            id="skip version distance check for rawhide",
        ),
        pytest.param(
            "3.10.0",
            "4.0.0",
            "f38",
            r"\d+\.\d+\.",
            False,
            id="proposed version far too distant for f38",
        ),
        pytest.param(
            "3.10.0",
            "3.10.1",
            "f38",
            r"\d+\.\d+\.",
            True,
            id="proposed version ok for f38",
        ),
    ),
)
def test_check_version_distance(
    current_version,
    proposed_version,
    target_branch,
    version_update_mask,
    exp,
):
    flexmock(api).should_receive("get_branches").and_return({"f38"})
    package_config = flexmock(
        version_update_mask=version_update_mask,
    )
    config = Config()

    assert (
        PackitAPI(config, package_config).check_version_distance(
            current_version,
            proposed_version,
            target_branch,
        )
        == exp
    )


@pytest.mark.parametrize(
    "proposed_version, version_update_specifiers, exp",
    (
        pytest.param(
            "4.0.0",
            None,
            True,
            id="no specifiers configured",
        ),
        pytest.param(
            "4.0.0",
            ">=3.0, <4.0",
            False,
            id="proposed version does not satisfy specifiers",
        ),
        pytest.param(
            "3.11.0",
            ">=3.0, <4.0",
            True,
            id="proposed version satisfies specifiers",
        ),
        pytest.param(
            "4.0.0",
            "!=4.0.0",
            False,
            id="proposed version excluded by specifiers",
        ),
        pytest.param(
            "4.0.0",
            ">=3.0",
            True,
            id="proposed version satisfies open-ended specifier",
        ),
        pytest.param(
            "3.10.5",
            "~=3.10.0",
            True,
            id="proposed version satisfies compatible release specifier",
        ),
        pytest.param(
            "3.11.0",
            "~=3.10.0",
            False,
            id="proposed version too distant for compatible release specifier",
        ),
        pytest.param(
            "4.0.0",
            ">>>invalid",
            False,
            id="invalid specifier returns False",
        ),
        pytest.param(
            "not-a-version",
            ">=3.0",
            False,
            id="unparseable proposed version returns False",
        ),
    ),
)
def test_check_accepted_version(
    proposed_version,
    version_update_specifiers,
    exp,
):
    package_config = flexmock(
        version_update_specifiers=version_update_specifiers,
    )
    config = Config()

    assert (
        PackitAPI(config, package_config).check_accepted_version(
            proposed_version,
        )
        == exp
    )


@pytest.mark.parametrize(
    "package_name, version, response, result",
    (
        pytest.param(
            "python-ogr",
            "1.0.0",
            [
                flexmock(id=1, summary="python-ogr-1.1.1 is available"),
                flexmock(id=2, summary="python-ogr-1.0.0 is available"),
            ],
            "rhbz#2",
        ),
        pytest.param(
            "python-ogr",
            "2.0.0",
            [
                flexmock(id=1, summary="python-ogr-1.1.1 is available"),
                flexmock(id=2, summary="python-ogr-1.0.0 is available"),
            ],
            None,
        ),
        pytest.param(
            "python-ogr",
            "2.0.0",
            [
                flexmock(id=1, summary="python-ogr-1.1.1 is available"),
                flexmock(id=2, summary="python-ogr-1.0.0 is available"),
                flexmock(id=2, summary="python-ogr-2.0 is available"),
            ],
            None,
        ),
    ),
)
def test_get_upstream_release_monitoring_bug(package_name, version, response, result):
    flexmock(Bugzilla).new_instances(flexmock(query=lambda *_, **__: response))
    assert (
        PackitAPI.get_upstream_release_monitoring_bug(package_name, version) == result
    )


@pytest.mark.parametrize(
    "local_archive_names, existing_files, git_tracked_files, expected_to_upload",
    [
        pytest.param(
            ["pkg.service"],
            ["pkg.service"],
            ["pkg.service"],
            [],
            id="local-source-is-git-tracked-skipped",
        ),
        pytest.param(
            ["pkg.service"],
            ["pkg.service"],
            [],
            ["pkg.service"],
            id="local-source-not-git-tracked-uploaded",
        ),
        pytest.param(
            ["pkg.service"],
            [],
            [],
            [],
            id="local-source-missing-skipped",
        ),
        pytest.param(
            ["pkg.service", "pkg.socket"],
            ["pkg.service", "pkg.socket"],
            ["pkg.service"],
            ["pkg.socket"],
            id="mixed-only-untracked-uploaded",
        ),
    ],
)
def test_get_local_archives_to_upload_skips_git_tracked(
    api_mock,
    tmp_path,
    local_archive_names,
    existing_files,
    git_tracked_files,
    expected_to_upload,
):
    """
    https://github.com/packit/packit/issues/2365

    ``get_local_archives_to_upload`` is the single point that decides whether
    a local ``Source`` (no URL) is uploaded to the lookaside cache. A file
    that is already tracked in dist-git's Git index must be skipped — that is
    what the workaround in
    ``docs/configuration/downstream/source-files-in-dist-git`` relies on.
    """
    api_mock.dg.should_receive("local_archive_names").and_return(local_archive_names)
    api_mock.dg.should_receive("absolute_source_dir").and_return(tmp_path)
    api_mock.dg.should_receive("git_tracked_files").and_return(git_tracked_files)
    # ``local_project_mock`` in conftest stubs ``Path.write_text`` to a no-op,
    # so create the files with ``touch`` instead.
    for filename in existing_files:
        (tmp_path / filename).touch()

    result = api_mock.get_local_archives_to_upload()

    assert result == [tmp_path / name for name in expected_to_upload]
