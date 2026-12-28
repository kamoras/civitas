#!/usr/bin/env bash
#
# Pull-based deploy check — run via cron every 5 min.
#
# Replaces the old self-hosted-GitHub-Actions-runner deploy path (cd.yml,
# removed 2026-07). Once this repo went public, a self-hosted runner
# meant any workflow file a PR could introduce — not just cd.yml's own,
# correctly-gated trigger — was a potential path to arbitrary code
# execution on this machine (GitHub's own guidance: self-hosted runners
# "should almost never be used for public repositories"). This script
# has the Pi pull from GitHub on its own schedule instead; GitHub Actions
# never executes anything here anymore. See AGENTS.md "CI/CD".
#
# 2026-07: deploy.sh (hand-rolled blue/green: slot bookkeeping, dynamic
# nginx templating, manual health-check-then-flip) is gone. Docker Swarm
# mode (single-node — `docker swarm init` was a one-time setup step, not
# part of this script) now provides all of that natively via
# `docker stack deploy`'s update_config (start-first = zero-downtime,
# failure_action: rollback = automatic revert on a failed health check).
# The only things left here are policy checks Swarm has no concept of:
# don't ship a commit whose CI failed, and don't deploy over a running
# pipeline.

set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

LOCK=/tmp/civitas-deploy-check.lock
exec 200>"$LOCK"
flock -n 200 || exit 0   # a previous check/deploy is still running

log() { echo "$(date -Iseconds) $*" >> deploy-poll.log; }

# How old main's tip must be, with no CI run listed, before this starts one
# (the CI gate below): one cron tick.
CI_DISPATCH_AFTER_S=${CI_DISPATCH_AFTER_S:-300}

# What we last actually finished deploying — not `git rev-parse HEAD`.
# HEAD gets reset to origin/main below *before* the build/deploy runs, so
# using HEAD as "already handled" would make a deferred cycle (pipeline
# busy) look like "nothing new" forever after that reset, and cron would
# never retry it. Only updated on a confirmed-successful deploy, below.
DEPLOYED_MARKER=.last-deployed-sha
LOCAL=$(cat "$DEPLOYED_MARKER" 2>/dev/null || git rev-parse HEAD)
# A fresh host (docs/self-hosting.md): no marker and no civitas stack yet.
# HEAD of a fresh clone is origin/main, which would read as "already
# deployed" and the first deploy would never happen. Only a listing that
# succeeded counts; a docker that can't be asked keeps the HEAD fallback.
if [[ ! -f "$DEPLOYED_MARKER" ]] \
  && listed=$(docker service ls -q --filter label=com.docker.stack.namespace=civitas 2>/dev/null) \
  && [[ -z "$listed" ]]; then
  LOCAL=none
fi

git fetch origin main --quiet
REMOTE=$(git rev-parse origin/main)

if [[ "$LOCAL" == "$REMOTE" ]]; then
  exit 0   # nothing new
fi

# Deploying restarts the pipeline service (docker-compose.swarm.yml; it was
# the backend service until the API and pipeline were split into two), which
# kills any pipeline run in progress (observed 2026-07: a deploy landed 11 minutes into a manually-
# triggered House pipeline run, which then failed with "Cleared by admin
# (container restart)" — that particular case was an intentional deploy-
# over, but an *unintended* collision with the nightly scheduled run is
# exactly this same failure mode). Skip this cycle if a pipeline is
# currently running; cron retries every 5 min, so the commit deploys as
# soon as the pipeline is idle.
#
# Found 2026-07-21 investigating a House pipeline run that died mid-flight
# three separate times with no obvious cause: this check has been a
# complete no-op since the Swarm migration (#176, 2026-07-19) and never
# caught it. It queries http://localhost:8000, but docker-compose.swarm.yml
# resets backend's published ports to none (`ports: !reset []` — see that
# file's own comment on why) — that port hasn't been reachable from the
# host since. The curl failure fell through to `|| echo '{}'`, which reads
# as "no pipeline running" and deploys anyway: exactly the three restarts
# (18:47, 19:01, 19:16 UTC that day) that killed the House run, each one
# lining up second-for-second with an ordinary "deploy OK" log entry.
# civitas_nginx is the only service still `deploy`-published under Swarm
# (host port 8081 — see docker-compose.swarm.yml), and it proxies
# /api/admin/ to the pipeline service on the overlay network — the process
# whose memory holds the run flags this reads. Also fail closed now: an unreachable
# admin API is ambiguous, not evidence nothing is running, so a curl error
# defers the same as a confirmed-running pipeline instead of deploying
# through it blind.
#
# Checked twice, not once (found 2026-07-23): the image build below takes
# several minutes on Pi-class hardware, so a clean check here can go stale
# before `docker stack deploy` actually restarts backend — a nightly
# pipeline run that starts mid-build sails right through. Second call
# sits immediately before the stack deploy, as close to the actual
# restart as this script gets.
# The pipeline's status asked of its own container, bypassing nginx: the
# admin API on its loopback, with the token the container already has from
# .env. Fails (non-zero, no output) when no pipeline container is running
# here or it doesn't answer.
pipeline_status_directly() {
  local container
  container=$(docker ps -q --filter "label=com.docker.swarm.service.name=civitas_pipeline" | head -n1)
  [[ -n "$container" ]] || return 1
  docker exec "$container" python -c '
import os, sys, urllib.request
req = urllib.request.Request("http://localhost:8000/api/admin/pipeline/status",
                             headers={"Authorization": "Bearer " + os.environ.get("ADMIN_TOKEN", "")})
try:
    sys.stdout.write(urllib.request.urlopen(req, timeout=5).read().decode())
except Exception:
    sys.exit(1)
' 2>/dev/null
}

_busy_reason=""
pipeline_is_busy() {
  local admin_token status
  _busy_reason=""
  admin_token=$(grep '^ADMIN_TOKEN=' .env 2>/dev/null | cut -d= -f2-)
  [[ -z "$admin_token" ]] && return 1   # not configured — can't check, don't block
  # Through nginx first; when that fails, from inside the pipeline's own
  # container — a broken nginx (the release this deploy would fix) must not
  # read as a pipeline that can't be seen, or every deploy defers forever.
  if ! status=$(curl -fsS --max-time 5 \
    -H "Authorization: Bearer $admin_token" \
    "http://localhost:8081/api/admin/pipeline/status" 2>/dev/null) \
    && ! status=$(pipeline_status_directly); then
    # The status lives in the pipeline service. If that service exists and
    # has no task running or starting — a starting task may already be
    # running its startup jobs before its healthcheck passes — nothing can
    # be running in it, and deferring would block the very deploy that
    # fixes it, forever. A crash-looping task spends most of its time
    # "Starting", but its restart_policy (max_attempts: 3,
    # docker-compose.swarm.yml) ends the loop within minutes, and from
    # then on this lets the fix through (live-checked on a swarm).
    # Only a listing that succeeded counts: a `docker service ps` that
    # failed says nothing about the tasks, and must defer like the curl.
    # No civitas_pipeline service at all (a fresh host's first deploy):
    # nothing can be running in it. Again only a listing that succeeded.
    local tasks listed
    if listed=$(docker service ls -q --filter label=com.docker.stack.namespace=civitas 2>/dev/null) \
      && [[ -z "$listed" ]]; then
      log "pipeline status unreachable and no civitas stack is deployed yet — nothing to wait for"
      return 1
    fi
    if docker service inspect civitas_pipeline >/dev/null 2>&1 \
      && tasks=$(docker service ps civitas_pipeline --filter desired-state=running --format '{{.CurrentState}}' 2>/dev/null) \
      && ! grep -qE '^(Running|Starting)' <<<"$tasks"; then
      log "pipeline status unreachable and civitas_pipeline has no running or starting task — nothing to wait for"
      return 1
    fi
    _busy_reason="couldn't reach pipeline status"
    return 0
  fi
  # Checks the five heavy/nightly pipelines this guard exists for, by
  # parsing the JSON and reading top-level keys, not a flat text match.
  # A plain grep for `"isRunning":true` also matched the unrelated,
  # lightweight actionRefresh.isRunning field nested in the same JSON blob
  # — both use the literal key name "isRunning", so no substring regex can
  # tell them apart. Found 2026-07-27: a wedged action-center refresh
  # (is_running stuck true in-memory after an uncaught exception — see
  # action_center.py) blocked deploys for 5+ hours with no real pipeline
  # running.
  #
  # electionIsRunning was MISSING until 2026-09-22, and the omission cost
  # a real run: a deploy landed 5 minutes into election run #39 and the
  # restart killed it. Election is the LAST phase of the nightly chain
  # (senate -> supplementary -> house -> stock -> election), so it is the
  # phase most likely to still be going when a day's deploys finally get
  # their turn — exactly the case this guard exists for. The admin
  # endpoint has always published the field; only this tuple was short.
  #
  # exploreIndexIsRebuilding: a rebuild of the Explore vector index (at
  # start, in an Explore run, or an admin re-embed) runs twenty-odd minutes
  # on the Pi with semantic search off; a restart throws it away and the
  # next start begins it again.
  #
  # pipelineChainIsRunning: a chain of pipelines (nightly or triggered)
  # between its links, or waiting out another run before retrying one —
  # a restart then drops the links it has yet to run.
  #
  # exploreIsRunning: an Explore run holding its lease — a triggered or
  # startup run has no run row, and its top-up can run twenty-odd minutes.
  #
  # A killed run's row is swept on the next startup
  # (main._invalidate_orphaned_pipelines, every pipeline's table since
  # 2026-09-27); before that only the Senate's was, and a killed election
  # run read "running" until STALE_PIPELINE_TIMEOUT aged it out.
  if echo "$status" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    sys.exit(1)
sys.exit(0 if any(d.get(k) for k in
    ("isRunning", "houseIsRunning", "stockTradesIsRunning",
     "supplementaryIsRunning", "electionIsRunning", "dataResetIsRunning",
     "exploreIndexIsRebuilding", "exploreIsRunning", "pipelineChainIsRunning")
) else 1)
'; then
    _busy_reason="a pipeline or pipeline chain, data reset, Explore run or Explore index rebuild is running"
    return 0
  fi
  # The hourly action refresh is waited for too, but only while it is
  # young. A deploy kills it (it runs in a thread, so SIGTERM skips its
  # cleanup), and at ~20 minutes a run it occupies a third of every hour:
  # on a day of steady deploys (22 on 2026-09-26) most refreshes died and
  # nothing published. The age cap keeps the 2026-07-27 failure out: an
  # is_running flag wedged true must not hold deploys for hours.
  # ACTION_REFRESH_WAIT_MIN is twice the longest run measured
  # (1205s, 2026-09-27).
  if echo "$status" | ACTION_REFRESH_WAIT_MIN=40 python3 -c '
import json, os, sys
from datetime import datetime, timedelta, timezone
try:
    ar = json.load(sys.stdin).get("actionRefresh") or {}
    started = datetime.fromisoformat(ar["startedAt"])
except (ValueError, KeyError, TypeError):
    sys.exit(1)
if started.tzinfo is None:
    started = started.replace(tzinfo=timezone.utc)
age = datetime.now(timezone.utc) - started
sys.exit(0 if ar.get("isRunning") and age < timedelta(minutes=int(os.environ["ACTION_REFRESH_WAIT_MIN"])) else 1)
'; then
    _busy_reason="the action refresh is running"
    return 0
  fi
  return 1
}

if pipeline_is_busy; then
  log "new commit ${REMOTE:0:8} available but ${_busy_reason} — deferring"
  exit 0
fi

log "new commit on main: ${REMOTE:0:8} (was ${LOCAL:0:8})"
git reset --hard origin/main

# The enforcement point whatever GitHub's branch settings say (this was
# written when the repo was private on a free plan, where branch protection
# wasn't available): ship only a commit whose CI run on main succeeded.
# Until 2026-11 this refused only a failed run, so a commit whose CI was
# still running, or had no run at all, deployed within five minutes; with
# Dependabot updates merging on their own (dependabot-auto-merge.yml) that
# would ship a bump before main's CI had a say. A run still going, or not
# started, waits: the marker isn't moved, so the next tick asks again.
# Override with FORCE_DEPLOY=1.
if [[ -z "${FORCE_DEPLOY:-}" ]] && command -v gh >/dev/null 2>&1; then
  # "none" is said by the filter, not read from a null: gh prints a null as
  # an empty line, the same as a run in progress or a gh that failed. Until
  # 2026-12-28 this matched "null", so a Dependabot merge at main's tip
  # never got its CI run and held every deploy until the next push.
  ci_conclusion=$(gh run list --commit "$REMOTE" --workflow CI \
    --json conclusion --jq 'if length == 0 then "none" else .[0].conclusion end' 2>/dev/null || true)
  case "$ci_conclusion" in
    success) ;;
    failure|cancelled|timed_out|startup_failure)
      log "CI $ci_conclusion for $REMOTE — not deploying (FORCE_DEPLOY=1 to override)"
      exit 1
      ;;
    none)
      # No run at all. A merge made with a workflow's own GITHUB_TOKEN (the
      # Dependabot auto-merge) starts no push run, so start one on main.
      # Only once the commit is older than a tick: an ordinary push's own
      # run can take a moment to be listed, and a second run would be waste.
      committed=$(git log -1 --format=%ct "$REMOTE" 2>/dev/null || echo 0)
      if (( $(date +%s) - committed > CI_DISPATCH_AFTER_S )); then
        if gh workflow run CI --ref main >/dev/null 2>&1; then
          log "no CI run for $REMOTE — started one on main; deploying once it succeeds"
        else
          log "no CI run for $REMOTE and starting one failed — asking again next tick"
        fi
      else
        log "no CI run for $REMOTE yet — waiting for its push run"
      fi
      exit 0
      ;;
    *)
      log "CI not finished for $REMOTE (${ci_conclusion:-in progress}) — deploying once it succeeds"
      exit 0
      ;;
  esac
fi

# Whether every replica `service` wants is running the service's current
# image. With a HEALTHCHECK, Swarm holds a task in "starting" until it
# passes, so "Running" here means healthy. The image comparison is what
# makes this about the new release: during a start-first update the old
# task is Running too, and wait_for_rollout's state check alone relies on
# Swarm having flipped UpdateStatus to "updating" before its first read.
# The two sides are compared in one form (normalize_image).
# An image reference in one form: `docker service ps` prints the short one,
# the spec may hold a digest or the registry-qualified one.
normalize_image() {
  local ref="${1%%@*}"
  ref="${ref#docker.io/}"
  ref="${ref#library/}"
  echo "$ref"
}

service_is_up() {
  local service="$1" desired image running
  desired=$(docker service inspect "$service" --format '{{.Spec.Mode.Replicated.Replicas}}' 2>/dev/null) || return 1
  image=$(docker service inspect "$service" --format '{{.Spec.TaskTemplate.ContainerSpec.Image}}' 2>/dev/null) || return 1
  image=$(normalize_image "$image")
  running=$(docker service ps "$service" --filter desired-state=running --format '{{.Image}}|{{.CurrentState}}' 2>/dev/null \
    | while IFS='|' read -r task_image task_state; do
        [[ "$(normalize_image "$task_image")" == "$image" && "$task_state" == Running* ]] && echo x
      done | wc -l)
  [[ -n "$image" && "$desired" =~ ^[0-9]+$ && "$desired" -gt 0 && "$running" -ge "$desired" ]]
}

wait_for_rollout() {
  local service="$1" timeout="${2:-180}"
  for i in $(seq 1 "$timeout"); do
    local state
    state=$(docker service inspect "$service" --format '{{.UpdateStatus.State}}' 2>/dev/null || echo "")
    case "$state" in
      completed|"")
        # Empty is also what a service has on the deploy that creates it
        # (it was never updated), so an empty state proves nothing on its
        # own: wait for its replicas to be up and healthy too.
        if service_is_up "$service"; then
          log "$service rollout complete after ${i}s"
          return 0
        fi
        ;;
      paused|rollback_started|rollback_completed|rollback_paused)
        # Only this deploy's: a state left from an earlier update can still
        # be read before Swarm flips to "updating". An update that started
        # before this deploy did isn't this deploy's — keep waiting.
        local started
        started=$(docker service inspect "$service" \
          --format '{{if .UpdateStatus}}{{if .UpdateStatus.StartedAt}}{{.UpdateStatus.StartedAt.Unix}}{{end}}{{end}}' 2>/dev/null || echo "")
        if [[ "$started" =~ ^[0-9]+$ && -n "${DEPLOY_STARTED:-}" && "$started" -lt $((DEPLOY_STARTED - 5)) ]]; then
          sleep 1
          continue
        fi
        if [[ "$state" == paused ]]; then
          log "$service rollout failed (state=$state) — Swarm paused the update"
        else
          log "$service rollout failed (state=$state) — Swarm auto-rolled back"
        fi
        return 1
        ;;
    esac
    sleep 1
  done
  log "$service rollout did not converge within ${timeout}s"
  return 1
}

deploy_ok=1
IMAGE_TAG="sha-${REMOTE:0:7}"
export IMAGE_TAG

# `docker stack deploy -c a -c b` does its own, more limited multi-file
# merge than `docker compose config` — live-verified two ways this breaks:
# it doesn't apply the compose-spec `!reset` tag (docker-compose.swarm.yml
# relies on it to clear backend/frontend/llama-server's published ports — without
# it they silently keep the base file's ports, live-tested), and it
# rejects a couple of `docker compose config`'s own output quirks (a
# top-level `name:` key, and `ports[].published` written as a quoted
# string). Pre-resolving with `docker compose config` (which does handle
# `!reset` correctly) and patching those two output quirks, then feeding
# `docker stack deploy` a single already-merged file, sidesteps all of it.
RESOLVED=/tmp/civitas-resolved-stack.yml
{
  docker compose -f docker-compose.yml -f docker-compose.swarm.yml build backend frontend nginx
} >> deploy-poll.log 2>&1 || deploy_ok=0

# No image ships trusting a distrusted root (AGENTS.md "Distrusted roots"):
# reads every trust store out of the images just built.
if [[ "$deploy_ok" == "1" ]]; then
  ./check-trust-stores.sh "civitas-backend:$IMAGE_TAG" "civitas-frontend:$IMAGE_TAG" \
    "civitas-nginx:$IMAGE_TAG" >> deploy-poll.log 2>&1 || {
    deploy_ok=0
    log "commit ${REMOTE:0:8}: an image trusts a distrusted root (check-trust-stores.sh) — not deploying"
  }
fi

if [[ "$deploy_ok" == "1" ]] && pipeline_is_busy; then
  log "commit ${REMOTE:0:8} built but ${_busy_reason} — deferring stack deploy"
  exit 0
fi

if [[ "$deploy_ok" == "1" ]]; then
  {
    docker compose -f docker-compose.yml -f docker-compose.swarm.yml config \
      | grep -v '^name:' \
      | sed -E 's/published: "([0-9]+)"/published: \1/' \
      > "$RESOLVED"
    # --prune: without it, a service removed from the compose files (e.g.
    # the ollama removal in #448) keeps running indefinitely as an orphan
    # instead of being torn down on the next deploy — live-verified: the
    # first post-#448 deploy left civitas_ollama at 1/1 with no prune.
    # When this deploy's updates began: wait_for_rollout tells this
    # deploy's failure states from ones left by an earlier update by it.
    DEPLOY_STARTED=$(date +%s)
    docker stack deploy -c "$RESOLVED" civitas --prune --detach=true
  } >> deploy-poll.log 2>&1 || deploy_ok=0
fi

# Every unused image of the stack's own repositories (see the prune below).
STACK_IMAGE_REPOS=(civitas-backend civitas-frontend civitas-nginx ghcr.io/ggml-org/llama.cpp)
prune_stack_images() {
  local used repo id tagged digested ref
  # The images any container uses, running or stopped, by full ID. Checked
  # by ID rather than left to `docker image rm` refusing: an image with two
  # tags (a rebuild whose content didn't change gets the new commit's tag
  # beside the old one) only loses the tag asked for, and if that is the tag
  # a Swarm service names, its next task can't start. If the containers
  # can't be listed, prune nothing.
  used=$(docker ps -aq | xargs -r docker inspect --format '{{.Image}}') || return 0
  for repo in "${STACK_IMAGE_REPOS[@]}"; do
    # By tag, or by digest for one pulled by digest (llama-server's).
    docker image ls --no-trunc --filter "reference=$repo" \
      --format '{{.ID}} {{.Repository}}:{{.Tag}} {{.Repository}}@{{.Digest}}' \
      | while read -r id tagged digested; do
          grep -qxF "$id" <<<"$used" && continue
          ref=$tagged
          [[ "$ref" == *:"<none>" ]] && ref=$digested
          [[ "$ref" == *@"<none>" ]] && continue
          docker image rm "$ref" >/dev/null 2>&1 || true
        done
  done
}

stack_deployed=0
if [[ "$deploy_ok" == "1" ]]; then
  stack_deployed=1
  for svc in civitas_backend civitas_pipeline civitas_frontend civitas_nginx; do
    wait_for_rollout "$svc" 180 || deploy_ok=0
  done
fi

# nginx caches every public API read (nginx/civitas.conf), and during a
# rollout the new nginx task can cache the old backend's responses — a
# response shape the new frontend may not read (and, if a service rolled
# back, the reverse). Once the rollout has settled, start a new cache epoch:
# the epoch is part of every cache key, so nothing cached before is matched
# again, and the old entries age out through nginx's own cache manager. A
# graceful reload, not a restart: requests in flight finish; checked first
# (nginx -t), since a reload that fails only logs and exits 0. (Deleting the
# cache files instead left nginx's index pointing at files that were gone.)
purge_nginx_cache() {
  local container epoch
  epoch=$(date +%s)
  for container in $(docker ps -q --filter "label=com.docker.swarm.service.name=civitas_nginx"); do
    docker exec "$container" sh -c \
      "printf '\"~.\" \"%s\";\n' '$epoch' > /etc/nginx/cache-epoch/epoch.conf && nginx -t -q && nginx -s reload" \
      || log "couldn't start a new nginx cache epoch in $container — entries expire within their max-age"
  done
}

# After any rollout, successful or not: a service that rolled back still
# ran the new release for a while, and nginx may hold what it served.
if [[ "$stack_deployed" == "1" ]]; then
  purge_nginx_cache
fi

if [[ "$deploy_ok" == "1" ]]; then
  log "deploy OK"
  echo "$REMOTE" > "$DEPLOYED_MARKER"

  # Every deploy builds a new set of backend/frontend/nginx images tagged
  # with this commit's SHA and leaves the previous commit's images behind
  # (each backend image is ~9.5GB) — nothing ever pruned them. Found
  # 2026-07-21 investigating an 85%-full disk: 92.7GB in unused images +
  # 19.4GB in stale BuildKit layer cache, 0% of it live application data.
  # Safe to run right here: Swarm's own automatic rollback-on-failed-
  # healthcheck (update_config.failure_action: rollback) happens *during*
  # the stack deploy above, using images already present — by the time
  # this runs, wait_for_rollout has already confirmed the new image is
  # healthy, so the previous commit's image is no longer needed for that.
  # `docker image prune -a` only removes images with zero containers
  # (running or stopped), so the image actually backing every current
  # service is never at risk regardless of timing.
  #
  # Build cache is different from images: `docker builder prune -a` (the
  # first version of this fix, 2026-07-21) wiped ALL of it every deploy,
  # not just old entries — live-observed forcing the very next deploy back
  # to a from-scratch build (recompiling numpy/chroma-hnswlib, reinstalling
  # every pip package) instead of reusing unchanged dependency layers,
  # turning what should be a ~1min incremental build into a 10+ min one on
  # Pi-class hardware. `--keep-storage` caps total cache size instead of
  # clearing it, so BuildKit's own LRU eviction — not this script — decides
  # what to drop, preserving the most-recently-used layers that make
  # consecutive deploys (usually just an app-code change, not a
  # requirements.txt change) fast.
  #
  # Images: only this stack's own, not `docker image prune -a`, which took
  # every unused image on the host, another project's included
  # (docs/self-hosting.md). The images the stack runs are the three it
  # builds and llama-server's (docker-compose*.yml); `docker image rm`
  # without -f refuses one any container uses, running or stopped, which is
  # the rule prune -a applied. Base images (python, node, nginx) are left:
  # they may be another project's too, and change only on a version bump.
  { prune_stack_images; docker builder prune -f --keep-storage=15GB; } >> deploy-poll.log 2>&1 || true
else
  log "deploy FAILED"
  ntfy_url=$(grep '^ALERT_NTFY_URL=' .env 2>/dev/null | cut -d= -f2-)
  if [[ -n "$ntfy_url" ]]; then
    curl -fsS -d "civitas deploy failed — check deploy-poll.log on the Pi" "$ntfy_url" >/dev/null || true
  fi
fi
