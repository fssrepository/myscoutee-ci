# GitHub Actions conversion (MSC-129)

`config/ci/github-actions.yml` in every repository is the complete scheduler
conversion of the GitLab laboratory pipeline. The canonical template lives in
`examples/github-actions.yml`. It is deliberately outside `.github/workflows`:
this task does not install, dispatch, run or separately qualify it. Existing
GitHub workflows and Pages retain their previous settings. Repository-wide
Actions disabling is not part of this setup; only the new conversion is inactive.

`scripts/install-project-ci.py` includes the optional `mobile_builds` input
and its `LAB_MOBILE_BUILDS` binding only for projects whose `deploy` list
in `ci/projects.json` includes `netcup`.

## Correspondence

| GitLab | GitHub Actions |
| --- | --- |
| Commit push / dependency pipeline | Push / `repository_dispatch` |
| Prepare, dependencies | Candidate job, separate named steps |
| Automatic `build` (build + local storage) | Candidate steps for all non-DEB recipes |
| Manual admin-client `build` | `workflow_dispatch`, action `build`, existing candidate ID |
| Optional tests | `workflow_dispatch`, action `test` |
| Full DEB / KVM image assembly | Automatic DEB on x.y.0, manual `deb` for patches and `kvm` for KVM images |
| Manual release / publish | Manual `release`, then automatic downstream dispatch |
| Consumer release dependency | `myscoutee-dependency-release` event with immutable input metadata |
| VMware / KVM / monolith / Netcup deploy | Manual `deploy`, target selector; no release prerequisite |
| Optional infra preparation and VM startup | One manual `infra_start` action |
| GitLab agent installation/binding (`deploy:agent`) | Manual `cluster` action |
| Optional target verification | Manual `verify` after successful target deployment |
| Manual Pages branch update | Manual `pages`, target `github-pages` |

Both schedulers call `project.py`; GitHub's `github.py` maps context, materializes
secret FILE inputs temporarily and retains candidates by repository/run ID. A
candidate records its source and shared-library SHA; resuming with a different
library fails. One trusted self-hosted `lab-build` runner with persistent storage
is required. Do not route these jobs onto ephemeral hosted runners or unrelated
machines. The candidate ID is printed in the initial run's summary.

This is a scheduler conversion **with the same local GitLab registries**. It
requires the local GitLab project mirrors, group bot and package/container
services. GitHub owns actions and consumer events; the shared publish adapter
records releases on both providers and promotes to GitHub Packages/GHCR. The
local GitLab URL must be reachable from that self-hosted runner. Nothing is
published by merely creating a candidate.

## Explicit installation and configuration

```sh
python3 scripts/install-github-actions.py ../ --project myscoutee-backend
# Review and commit the generated .github/workflows/laboratory.yml yourself.
python3 scripts/configure.py --provider github --all-projects
python3 scripts/configure.py --provider github --all-projects --apply
```

Configuration reads versioned declarations and ignored `.env`/private files.
`LAB_CI_REF` must identify the same reviewed CI commit already available on GitHub;
`LAB_CI_REPOSITORY` defaults to `fssrepository/myscoutee-ci`. Configure
`LAB_CANDIDATE_ROOT` as an absolute private directory on the runner. The saved
`LAB_GITHUB_TOKEN` needs cross-repository contents/actions/event publication and
package permissions. The built-in repository token cannot replace that access.

Project environment declarations are applied to each GitHub environment using
`--env`. Select `kvm` for the `kvm` action, the deployment's target for deploy and
verify, and `github-pages` for Pages. Repository secrets contain shared inputs;
environment secrets hold target-specific FILE contents. Manual dispatch is the
portable gate; reviewer protection is optional and subject to the account plan.
The conversion accepts the default branch and `feature/*` pushes, without
fork/PR jobs. Feature candidates can build and deploy manually to VMware;
release/downstream/Pages are rejected outside the default branch.

Retries never silently rebuild an already completed phase. If publication fails
partway across providers, inspect the partial result and reconcile deliberately;
immutable release tags are never overwritten. A consumer dispatch receipt proves
only dispatch, not downstream pipeline success.

References: [workflow syntax](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax),
[repository events](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#repository_dispatch).

## Tagged application releases

The [application release workflow](../../../.github/workflows/partial.yml)
runs on a GitHub-hosted Linux runner. The backend and template each pin this
workflow and invoke it manually from master. Enter the version without the
leading v. The corresponding tag must point to the exact master commit.

For `x.y.0`, the workflow uses the product's locked packaging tools, verifies
the tagged web and server inputs, and bundles all managed images. The release
job verifies the tag and checksum, then attaches the DEB and its SHA-256 file
to the GitHub release. Existing assets are preserved. Installation still
requires a signed release manifest from the trusted signing host.

For a patch, the selected images and client tools follow the partial update
flow. The server and application image labels use the same `x.y.0` base.
Deployment accepts that base in any supported server language. When the
installed DEB is older, the deployer checks each selected service before
backup or migration. Its running image must match a completed partial update
on the same major and minor version as the target. For example, the original
`1.6.1` hotfix allows `1.6.2` without listing `1.5.0` on new images.

Set `GHCR_TOKEN` in the product repository's `ghcr-publish` environment.
Restrict that environment to the master branch. Pass only this named secret
to the reusable workflow. Before building, it checks that the token belongs
to the publishing account and has the `write:packages` scope. The account
also needs write access to both packages. The automatic repository token
reads dependencies only. A missing publishing token stops the job.

The trusted deployment host verifies the release and signs the partial inventory
before running scripts/deploy.sh and scripts/verify-remote.sh for Netcup.
For local runs, create each candidate under the application's `.local/deploy/`
and pass the same candidate directory to both scripts. The local adapter uses
`.local/deploy/lab`. Isolated CI workspaces keep their existing `.lab` paths.
Keep SSH credentials and release signing keys on that host. This path leaves
the GitLab laboratory scheduler and the installed Debian package unchanged.

### Mobile releases

After publishing and verifying a mobile download, use the same signed Netcup
partial deployment with `LAB_PARTIAL_SERVICES=server` and, for example,
`LAB_MOBILE_BUILDS=apk=2`. Set this input for that deployment only. Supported
keys are `apk`, `play`, `huawei` and `ios`. Use commas for multiple channels.
Zero disables notices for a channel. Omitted channels keep their current values.
To withdraw a notice, repeat the deployment with the previous number or zero.

The installer validates the input before connecting. After service qualification
it atomically updates `/etc/<package>/update/mobile-builds.properties` on the
host. The API reads this directory through its existing read-only mount. For a
mobile-only release, reuse the active signed image inventory. The installer skips
an already healthy image and the running API picks up the new values within
five seconds of mobile traffic. The deployment receipt lists the requested builds.

## Tagged product releases from 1.6.0

The active owner workflows run separately from the laboratory scheduler.
The frontend tag builds Angular once, packages the web archive and Android
APK from that build, and publishes both in the frontend repository. The Go
server tag runs the unit tests and publishes the Linux executable and its
checksum in the server repository. Each owner uses its own GitHub token.
The frontend receives its Firebase client configuration as the Actions
secret `ANDROID_GOOGLE_SERVICES_BASE64`. Keep Android signing disabled.

Qualify the candidate on VMware first. From each standalone checkout,
`bash ../myscoutee-ci/scripts/owner-release.sh OWNER/REPO VERSION COMMIT push`
pushes a lightweight tag and waits for that exact run. The GitLab release
adapter uses the same command in wait mode after it pushes a GitHub tag.
A failed run stops propagation to dependent projects.

The application's `partial.yml` workflow consumes matching published inputs
from the projects listed in `config/ci/project.json`. While a gitlink exists,
the owner tag must also match it. The Template packages its own frontend
and compiles its embedded server using the same Go build script. Wait for
its frontend release before running the image workflow. No external
server or frontend tag is needed for the Template.

Choose the source of each component independently in the application
descriptor and the matching entry in `ci/projects.json`. Set `frontend` or
`server` to an active repository name in the same organization and list it
in `depends_on`. Omit a key to build that component inside the application.
Standalone owners use the frontend or server workflow wrapper in their own
repository. Existing submodules are optional additional revision checks.
The Template removed both gitlinks in f4737b1. Its archived repositories
are outside the release graph. Backend retained both paths in 938273276.

GitLab builds a local preview if an owner tag is absent and source exists.
It requires a fresh build with both configured releases before publication.
A failed distribution or a mismatched tag stops the pipeline. The GitLab
release job waits for the owner's GitHub workflow before enabling downstream
projects. An embedded frontend's tag and the application assets share the
same GitHub release.
