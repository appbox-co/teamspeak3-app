# Releasing teamspeak3 3.13.7-4

3.13.7-4 is the released 3.13.7-2 image (`repo.cylo.net/teamspeak3@sha256:890ddb40...`)
plus one layer: the start script from this commit and an empty
`SERVERADMIN_PASSWORD` in place of the old `Letmein123` default (see the
Dockerfile). 3.13.7-3 was the same Dockerfile with the previous start script.
`release/release-gate.py` is its gate and `release/registry-check.py` its
registry precondition. On the builder, from a context extracted with
`git archive` of the pushed commit:

    docker build --builder default --platform linux/amd64 --no-cache -t repo.cylo.net/teamspeak3:3.13.7-4 . \
      && ./release/release-gate.py repo.cylo.net/teamspeak3:3.13.7-4 \
      && docker push repo.cylo.net/teamspeak3:3.13.7-4

The gate pulls the 3.13.7-2 and 3.13.7-3 images by digest; remove them
with the rest of the job's images afterwards.

The rest of this file, `build-on-builder.sh`, `image.env` and
`verify-image.sh` describe the 3.13.7-2 PHP release.

## Releasing teamspeak3 3.13.7-2

The image is the deployed teamspeak3:latest digest with Debian's php8.2
packages upgraded in place (see the Dockerfile).

## 1. Is the patched PHP available?

Debian 12 is in LTS, so the fix arrives as a DLA for php8.2 in
bookworm-security. It is available when
https://security-tracker.debian.org/tracker/source-package/php8.2 lists
CVE-2026-109618 as fixed for bookworm (security), and the candidate on the
builder is newer than 8.2.34-1~deb12u1 (the version before the fix):

    docker run --rm debian:bookworm-slim sh -c 'apt-get update -qq && apt-cache policy php8.2-fpm'   # on the builder

## 2-5. Pin, build, gate, push

From a clean checkout of branch `php-multipart-fix` on the Mac, with
`<version>` the fixed php8.2 version from the DLA:

    git pull --ff-only origin php-multipart-fix
    release/build-on-builder.sh pin <version>
    git commit -am "Require php8.2 <version>"
    git push origin php-multipart-fix
    release/build-on-builder.sh release

`release` builds `repo.cylo.net/teamspeak3:3.13.7-2` on the builder from the
pushed commit, runs `release/verify-image.sh` and pushes only if the gate
passes, then prints the pushed digest.

A trial (never pushed) is `release/build-on-builder.sh trial <version>`.
