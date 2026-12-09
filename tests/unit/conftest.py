# Copyright Contributors to the Packit project.
# SPDX-License-Identifier: MIT

import copy
from pathlib import Path

import pytest
from flexmock import flexmock

from packit import api as packit_api
from packit.config import Config
from packit.distgit import DistGit
from packit.local_project import LocalProjectBuilder
from packit.sync import SyncFilesItem
from packit.upstream import GitUpstream
from tests.spellbook import CRONIE, get_test_config, initiate_git_repo


@pytest.fixture
def package_config_mock():
    files_to_sync = [
        SyncFilesItem(src=["specfile path"], dest="new specfile path"),
        SyncFilesItem(src=["packit config path"], dest="new packit config path"),
    ]
    mock = flexmock(
        files_to_sync=[],
        upstream_package_name="test_package_name",
        downstream_package_name="test_package_name",
        upstream_tag_template="_",
        upstream_project_url="_",
        allowed_gpg_keys="_",
        upstream_ref="_",
        create_sync_note=True,
        create_pr=False,
        actions=[],
        patch_generation_ignore_paths=[],
        patch_generation_patch_id_digits=4,
        is_sub_package=False,
        pkg_tool=None,
        version_update_mask="",
        version_update_specifiers="",
        parse_time_macros={},
        version_suffix=None,
        release_suffix=None,
    )
    mock.should_receive("get_base_env").and_return({})
    mock.should_receive("get_all_files_to_sync").and_return(files_to_sync)

    # simulate ‹MultiplePackages›
    mock._first_package = "default"
    mock.packages = {"default": mock}

    return mock


@pytest.fixture
def config_mock():
    conf = Config()
    conf._pagure_user_token = "test"
    conf._github_token = "test"
    conf.fas_user = "packit"
    conf.command_handler_work_dir = "/mock_dir/sandcastle"
    return conf


@pytest.fixture
def git_project_mock():
    return (
        flexmock(upstream_project_url="dummy_url", default_branch="rawhide")
        .should_receive("get_release")
        .and_return(flexmock(url="url"))
        .mock()
    )


@pytest.fixture
def git_repo_mock():
    return flexmock(
        git=flexmock(
            checkout=lambda *_: None,
            reset=lambda *_: None,
            clean=lambda *_, **__: None,
            fetch=lambda *_: None,
            execute=lambda *_: None,
            rebase=lambda *_, **__: None,
        ),
        remote=lambda *_: flexmock(refs=[flexmock(remote_head="")]),
        branches=[],
        create_head=lambda *_, **__: None,
        head=flexmock(
            reset=lambda *_, **__: None,
            commit=flexmock(hexsha="", summary=""),
        ),
        untracked_files=[],
    )


@pytest.fixture
def local_project_mock(git_project_mock, git_repo_mock):
    flexmock(Path).should_receive("write_text")
    return flexmock(
        git_project=git_project_mock,
        working_dir=Path("/mock_dir/sandcastle/local-project"),
        ref="mock_ref",
        git_repo=git_repo_mock,
        checkout_release=lambda *_: None,
        commit_hexsha="_",
        repo_name="package",
        git_url="some-url",
    )


@pytest.fixture
def upstream_mock(local_project_mock, package_config_mock):
    upstream = GitUpstream(
        config=get_test_config(),
        package_config=package_config_mock,
        local_project=LocalProjectBuilder().build(
            working_dir="test",
            git_url="my-git-url",
        ),
    )
    flexmock(upstream)
    upstream.should_receive("local_project").and_return(local_project_mock)
    upstream.should_receive("absolute_specfile_path").and_return("_spec_file_path")
    upstream.should_receive("absolute_specfile_dir").and_return("_spec_file_dir")
    upstream.should_receive("is_dirty").and_return(False)
    upstream.should_receive("create_patches")

    return upstream


@pytest.fixture
def distgit_mock(
    local_project_mock,
    config_mock,
    package_config_mock,
    mock_get_aliases,
):
    local_project = copy.copy(local_project_mock)
    local_project.working_dir = Path("/mock_dir/sandcastle/dist-git")
    distgit = DistGit(
        config=config_mock,
        package_config=package_config_mock,
        local_project=local_project,
    )
    flexmock(distgit)
    distgit.should_receive("is_dirty").and_return(False)
    distgit.should_receive("downstream_config").and_return(package_config_mock)
    distgit.should_receive("create_branch")
    distgit.should_receive("update_branch")
    distgit.should_receive("switch_branch")
    distgit.should_receive("commit")
    distgit.should_receive("push")
    distgit.should_receive("absolute_specfile_dir").and_return(Path("/mock_path"))
    distgit.should_receive("existing_pr").and_return(None)
    # the mocked git repo has no real commits to diff
    flexmock(packit_api).should_receive("get_commit_diff").and_return(
        [flexmock(a_path="pkg.spec", b_path="pkg.spec")],
    )
    # no Packit config in the default dist-git branch unless a test says otherwise
    flexmock(packit_api).should_receive("get_local_package_config").and_return(None)
    flexmock(packit_api).should_receive("get_package_config_from_repo").and_return(
        None,
    )
    return distgit


@pytest.fixture
def cronie(tmp_path: Path):
    """c8s dist-git repo with cronie"""
    remote_url = "https://git.centos.org/rpms/cronie"
    d = tmp_path / "cronie"
    initiate_git_repo(
        d,
        copy_from=CRONIE,
        push=False,
        remotes=[
            ("origin", remote_url),
        ],
        empty_commits_count=0,
        add_initial_content=False,
    )
    return d
