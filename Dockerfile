# TeamSpeak 3 Server 3.13.7-2: the deployed image
# (repo.cylo.net/teamspeak3:latest, Debian 12, php8.2 8.2.29-1~deb12u1) with
# only Debian's php8.2 packages upgraded to the security release.
#
# PHP serves only the bundled ts3web panel (nginx -> php-fpm8.2). The
# TeamSpeak server, the start script, the nginx site and the PHP
# configuration are unchanged; existing PHP configuration files are kept.
#
# PHP_FIXED_VERSION is the bookworm-security php8.2 with the fixes from the
# PHP security release of 21 October 2026 (CVE-2026-109618, CVE-2026-109619).
# The build fails unless apt installs at least that version for every php8.2
# package (release/build-on-builder.sh pin <version> changes it).

FROM repo.cylo.net/teamspeak3@sha256:f3ee3ce8bade7a152a11c60ab1cbd736e9573cb7c9b5283791a646142885298c

ARG PHP_FIXED_VERSION=8.2.35-1~deb12u1

RUN set -eu; \
    case "$PHP_FIXED_VERSION" in \
        [0-9]*) ;; \
        *) echo "PHP_FIXED_VERSION is not set; pin the fixed php8.2 version" >&2; exit 1 ;; \
    esac; \
    apt-get update; \
    php_packages=$(dpkg-query -W -f='${db:Status-Abbrev}|${binary:Package}|${source:Package}\n' \
        | awk -F'|' '$1 ~ /^ii/ && $3 == "php8.2" {print $2}'); \
    [ -n "$php_packages" ]; \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends --only-upgrade \
        -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold $php_packages; \
    for package in $php_packages; do \
        installed=$(dpkg-query -W -f='${Version}' "$package"); \
        dpkg --compare-versions "$installed" ge "$PHP_FIXED_VERSION" \
            || { echo "$package $installed is older than $PHP_FIXED_VERSION" >&2; exit 1; }; \
    done; \
    php-fpm8.2 -t; \
    apt-get clean; \
    rm -rf /var/lib/apt/lists/*
