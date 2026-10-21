# Releasing teamspeak3 3.13.7-2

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
