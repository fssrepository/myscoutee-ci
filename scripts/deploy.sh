#!/usr/bin/env bash
# Executed only by an explicitly pressed environment deployment job.
set -euo pipefail
umask 077
state="$(realpath -- "${1:?Pipeline state directory required}")"
scripts="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$scripts/remote.sh"
root="$(candidate_project_root "$state")"
cd "$root"
target="${LAB_TARGET:?Select kvm, vmware, monolith or netcup}"
case "$target" in kvm|vmware|monolith|netcup) ;; *) exit 2;; esac
version="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$state/plan.json")"
delivery="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["delivery"])' "$state/plan.json")"
delivery="${LAB_DEPLOY_FORMAT:-$delivery}"
packaging="$root/config/packaging/node_modules/@fssrepository/myscoutee-packaging"
package="$(jq -er .packageName config/packaging/release-project.json)"
dist="$state/dist"
mobile_builds="${LAB_MOBILE_BUILDS:-}"
if [[ -n "$mobile_builds" ]]; then
  [[ "$target" == netcup && "$delivery" == partial && ",${LAB_PARTIAL_SERVICES:-}," == *,server,* ]] || {
    echo 'Mobile build settings require a partial Netcup deployment of server.' >&2
    exit 2
  }
  python3 "$scripts/mobile_builds.py" --check "$mobile_builds"
fi
if [[ "$target" == kvm ]]; then
  : "${LAB_MICROSERVICES_SOURCE:?Select the pinned microservices checkout}"
  [[ -f "$dist/kvm-images.lock.json" ]] || { echo 'This candidate has no KVM image set; run its manual build first.' >&2; exit 1; }
  lock="$(python3 "$LAB_MICROSERVICES_SOURCE/tools/runtime_config.py" image-lock)"
  cmp "$dist/kvm-images.lock.json" "$lock"
  # Check actual readiness; optional infrastructure jobs need not have run in
  # this pipeline. Never start/provision a guest from application deployment.
  python3 "$LAB_MICROSERVICES_SOURCE/tools/vm.py" ready
  python3 "$LAB_MICROSERVICES_SOURCE/tools/workloads.py" up
  python3 "$LAB_MICROSERVICES_SOURCE/tools/workloads.py" status
  python3 "$LAB_MICROSERVICES_SOURCE/tools/workloads.py" forward
else
  : "${LAB_TRUSTED_PUBLIC_KEY:?Environment-scoped trusted public key FILE required}"
  : "${LAB_TRUSTED_KEY_FINGERPRINT:?Pin the independent public key fingerprint}"
  variant=
  if dpkg --compare-versions "$version" ge 1.6.0; then
    source "$packaging/release/lib/release-config.sh"
    source "$packaging/release/lib/release-project.sh"
    RELEASE_PROJECT_LANGUAGE="$(release_backend_language server)"
    variant="$(release_project_suffix "$version")"
  fi
  if [[ "$delivery" == partial ]]; then
    base="$(python3 "$scripts/version.py" "$version")"
    [[ "$version" != "$base" ]] || { echo 'An x.y.0 release requires a full DEB.' >&2; exit 1; }
    # Partial rollout retains the installed Debian version. Verify the sealed
    # candidate before sending it to the authenticated target.
    actual="sha256:$(openssl pkey -pubin -in "$LAB_TRUSTED_PUBLIC_KEY" -outform DER | sha256sum | cut -d ' ' -f1)"
    [[ "$actual" == "$LAB_TRUSTED_KEY_FINGERPRINT" ]] || { echo 'Public key fingerprint mismatch.' >&2; exit 1; }
    openssl pkeyutl -verify -pubin -inkey "$LAB_TRUSTED_PUBLIC_KEY" -rawin \
      -in "$dist/partial-SHA256SUMS" -sigfile "$dist/partial-SHA256SUMS.sig"
    (cd "$dist" && sha256sum --check --strict partial-SHA256SUMS)
    IFS=',' read -r -a services <<< "${LAB_PARTIAL_SERVICES:?Select product-supported services}"
    [[ "${LAB_PARTIAL_SERVICES}" =~ ^[a-z0-9-]+(,[a-z0-9-]+)*$ ]] || exit 1
    if [[ "$target" == netcup ]]; then
      # The release job signs the inventory after pulling back each published image.
      files=(published-images.json "$package-client-tools_$version.tar.gz")
      if [[ "${LAB_PARTIAL_DATA:-false}" == true ]]; then files+=(partial-data.tar.gz); fi
      for file in "${files[@]}"; do
        grep -Fxq "$(cd "$dist" && sha256sum -- "$file")" "$dist/partial-SHA256SUMS" || {
          echo "Missing signed release input: $file" >&2; exit 1;
        }
      done
      declare -A digests
      for service in "${services[@]}"; do
        digests[$service]="$(jq -er --arg version "$version" --arg service "$service" --arg variant "$variant" \
          --arg owner "${GITHUB_REPOSITORY_OWNER:?Set the GHCR owner}" \
          --slurpfile policy config/packaging/release-project.json '
          select(.version == $version) |
          ($policy[0].clientTools.services[] | select(.name == $service) | .imageService) as $key |
          ($policy[0].images[] | select(.service == $key)) as $image |
          ("ghcr.io/" + ($owner | ascii_downcase) + "/" + $image.repository) as $repo |
          (if $key == "server" then $variant else "" end) as $suffix |
          [.images[] | select(.service == $key and .reference == ($repo+":"+$version+$suffix+"-"+$image.tagSuffix))] |
          select(length == 1) | .[0].digest | select(startswith($repo+"@sha256:"))
          ' "$dist/published-images.json")"
        [[ "${digests[$service]}" =~ ^ghcr\.io/[a-z0-9._/-]+@sha256:[a-f0-9]{64}$ ]] || exit 1
      done
    fi
  fi
  prepare_remote_transport
  # The product installer owns config parsing and transport. Append immutable
  # release verification inputs; no credentials appear in command arguments.
  printf '\nRELEASE_PUBLIC_KEY_PATH=%q\nRELEASE_PUBLIC_KEY_FINGERPRINT=%q\nALLOW_UNSIGNED_LOCAL_PACKAGE=false\n' \
    "$LAB_TRUSTED_PUBLIC_KEY" "$LAB_TRUSTED_KEY_FINGERPRINT" >> "$config"
  source "$config"
  if [[ "$delivery" == partial ]]; then
    installed="$(remote_transport_run_root dpkg-query -W '-f=${db:Status-Status} ${Version}' "$package")"
    installed_base="${installed#installed }"
    if [[ -n "$variant" ]]; then
      installed_base="$(release_project_parse_deb "$installed_base" && printf '%s' "$RELEASE_PRODUCT_VERSION")" || installed_base=
    fi
    if [[ "$installed" != installed\ * || ! "$installed_base" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
      echo "Invalid $package installation for partial $version. Package state is $installed." >&2
      exit 1
    fi
    if [[ "$installed_base" != "$base" ]]; then
      dpkg --compare-versions "$installed_base" lt "$base" || {
        echo "Partial $version cannot replace $package $installed_base." >&2
        exit 1
      }
      # Use the same receipt and image checks as the locked client installer.
      # Check every selected service before backup, API stop or data changes.
      source "$packaging/client-tools/client-project.sh"
      RELEASE_PROJECT_POLICY=config/packaging/release-project.json
      state_root="$(jq -er .clientTools.stateDirectory "$RELEASE_PROJECT_POLICY")"
      server_dir="$(jq -er .clientTools.serverDirectory "$RELEASE_PROJECT_POLICY")"
      check_patch="$(release_project_patch_probe)"
      for service in "${services[@]}"; do
        policy="$(release_project_client_service "$service")"
        remote_transport_run_root bash -ec "$check_patch" \
          _ "$version" "${installed#installed }" "$policy" "$state_root" "$server_dir" || {
          echo "Partial $version requires $package $base or an applied ${version%.*}.x patch for $service." >&2
          exit 1
        }
      done
    fi
  fi
  if [[ "${LAB_PREPARE_HOST:-false}" == true ]]; then
    remote_transport_scp "$packaging/client-tools/prepare-debian13-minimal.sh" /tmp/myscoutee-prepare-host.sh
    remote_transport_run_root bash /tmp/myscoutee-prepare-host.sh
  fi
  if [[ "${LAB_EXISTING_INSTALLATION:-true}" == true ]]; then
    remote_transport_run_root env MYSCOUTEE_BACKUP_REQUIRE_COMPLETE=true \
      "/opt/$package/packaging/scripts/backup-production.sh"
  elif [[ "$delivery" != deb ]]; then
    echo 'A fresh host requires a full DEB installation before partial updates.' >&2
    exit 1
  fi
  if [[ "$delivery" == deb ]]; then
    printf 'RELEASE_MANIFEST_PATH=%q\n' "$dist/$package-release_$version$variant.json" >> "$config"
    CONFIG_FILE="$config" npm --prefix config/packaging run client -- install "$dist/${package}_${version}${variant}_amd64.deb"
  else
    remote="/tmp/$package-partial-$version-${CI_PIPELINE_ID:?}"
    [[ "$remote" =~ ^/tmp/[a-zA-Z0-9._-]+$ ]] || exit 1
    remote_transport_run mkdir -m 700 "$remote"
    tools="$package-client-tools_$version.tar.gz"
    remote_transport_scp "$dist/$tools" "$remote/$tools"
    remote_transport_run tar -xzf "$remote/$tools" -C "$remote"
    if [[ "$target" != netcup ]]; then
      remote_transport_scp "$dist/partial-images.tar" "$remote/partial-images.tar"
      remote_transport_run_root docker load -i "$remote/partial-images.tar"
      remote_transport_run rm -- "$remote/partial-images.tar"
    fi
    if [[ "${LAB_PARTIAL_DATA:-false}" == true ]]; then
      # Product data migrations are separately supplied by the existing owner.
      remote_transport_scp "$dist/partial-data.tar.gz" "$remote/partial-data.tar.gz"
      remote_transport_run tar -xzf "$remote/partial-data.tar.gz" -C "$remote"
      api_container="$(jq -er '.images[] | select(.service=="server") | .container' config/packaging/release-project.json)"
      api_service="$(remote_transport_run_root docker inspect --format '{{index .Config.Labels "com.docker.compose.service"}}' "$api_container")"
      [[ "$api_service" == server || "$api_service" == profilemanagement ]] || { echo 'Unexpected API service.' >&2; exit 1; }
      remote_transport_run_root "/opt/$package/packaging/scripts/myscoutee-compose.sh" stop "$api_service"
      remote_transport_run_root bash "$remote/partial-data/apply-partial-release-data.sh" "$remote/partial-data"
    fi
    for service in "${services[@]}"; do
      if [[ "$target" == netcup ]]; then
        action=install
        image="${digests[$service]}"
      else
        action=install-local
        reference="$(jq -er --arg service "$service" '.images[] | select(.service == $service) | .reference' "$dist/partial-images.json")"
        image="$(remote_transport_run_root docker image inspect --format '{{.Id}}' "$reference")"
      fi
      remote_transport_run_root env "MYSCOUTEE_TEMP_IMAGE_STOPPED_API=${LAB_PARTIAL_DATA:-false}" \
        bash "$remote/install-temporary-image.sh" "$action" "$service" "$image"
    done
    remote_transport_run_root "/opt/$package/packaging/scripts/qualify-deployment.sh" check --leave-running-on-failure
    remote_transport_run rm -r -- "$remote"
    # Publish only after every selected service has passed qualification.
    if [[ -n "$mobile_builds" ]]; then
      remote_transport_run_root python3 -c "$(cat "$scripts/mobile_builds.py")" "$package" "$mobile_builds"
    fi
  fi
fi
python3 - "$state" "$target" "$version" "$mobile_builds" <<'PY'
import json,pathlib,sys
state=pathlib.Path(sys.argv[1])
receipt={'target':sys.argv[2], 'version':sys.argv[3], 'installed':True}
if sys.argv[4]:
    receipt['mobileBuilds']={k:int(v) for k,v in (entry.split('=') for entry in sys.argv[4].split(','))}
if receipt['target']=='kvm':
    runtime=json.loads(pathlib.Path('config/microservices/deploy/runtime.json').read_text())
    receipt['url']='http://127.0.0.1:'+str(runtime['localPort'])
(state/('deployed-'+sys.argv[2]+'.json')).write_text(json.dumps(receipt)+'\n')
PY
