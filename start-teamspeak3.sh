#!/bin/bash
#
# Appbox TeamSpeak 3 start script.
#
#   /start-teamspeak3             container entry point: set the container up,
#                                 then run supervisord
#   /start-teamspeak3 ts3server   supervisor program: the TeamSpeak server
#   /start-teamspeak3 post-start  supervisor program: move the virtual server
#                                 to VOICE_PORT, then send the installed
#                                 callback once per container

export LD_LIBRARY_PATH=".:/data:/data/redist"

# ts3server.ini plus serveradmin_password, readable only by teamspeak3. It
# keeps the password off the ts3server command line and out of /data.
PRIVATE_INI=/run/ts3server/ts3server.ini

log() {
    echo "[start-teamspeak3] $*"
}

# The ServerQuery admin password comes from the Admin Password install field.
# The image has no built-in default, so refuse to start without one.
require_password() {
    if [ -z "${SERVERADMIN_PASSWORD:-}" ]; then
        echo "SERVERADMIN_PASSWORD is empty; refusing to start TeamSpeak without a ServerQuery admin password." >&2
        exit 1
    fi
    case "$SERVERADMIN_PASSWORD" in
        *$'\n'* | *$'\r'*)
            echo "SERVERADMIN_PASSWORD contains a line break; refusing to start TeamSpeak." >&2
            exit 1
            ;;
    esac
}

run_ts3server() {
    require_password
    cd /data || exit 1
    install -d -m 700 -o teamspeak3 -g teamspeak3 "${PRIVATE_INI%/*}" || exit 1
    # printf is a shell builtin, so the password is never on a command line.
    (umask 077 && { cat /data/ts3server.ini && printf 'serveradmin_password=%s\n' "$SERVERADMIN_PASSWORD"; } > "$PRIVATE_INI.new") || exit 1
    chown teamspeak3:teamspeak3 "$PRIVATE_INI.new" && mv -f "$PRIVATE_INI.new" "$PRIVATE_INI" || exit 1
    # When it creates the database, ts3server prints the serveradmin password
    # and API key on stderr, which is the container log. Hide both values.
    exec setpriv --reuid=teamspeak3 --regid=teamspeak3 --init-groups \
        ./ts3server inifile="$PRIVATE_INI" > /data/tsoutput \
        2> >(sed -u -E 's/(password|apikey)= "[^"]*"/\1= "(hidden)"/' >&2)
}

# --- ServerQuery on 127.0.0.1:QUERY_PORT, over bash's /dev/tcp -------------

# Sets SQ_ESCAPED to $1 escaped as a ServerQuery parameter value.
sq_escape() {
    local s=$1
    s=${s//\\/\\\\}
    s=${s//\//\\/}
    s=${s// /\\s}
    s=${s//|/\\p}
    s=${s//$'\a'/\\a}
    s=${s//$'\b'/\\b}
    s=${s//$'\f'/\\f}
    s=${s//$'\t'/\\t}
    s=${s//$'\v'/\\v}
    SQ_ESCAPED=$s
}

sq_open() {
    { exec 3<>"/dev/tcp/127.0.0.1/$QUERY_PORT"; } 2>/dev/null || return 1
    # The greeting is two lines: "TS3" and "Welcome to ...".
    local line
    IFS= read -r -t 15 -u 3 line && IFS= read -r -t 15 -u 3 line && return 0
    exec 3<&-
    return 1
}

# Sends one command. Sets SQ_BODY to the reply and SQ_ERROR to its error id;
# returns 0 when the error id is 0. Lines end in "\n\r".
sq_cmd() {
    local line
    printf '%s\n' "$1" >&3 || { SQ_ERROR=closed; return 1; }
    SQ_BODY=
    while IFS= read -r -t 30 -u 3 line; do
        line=${line#$'\r'}
        line=${line%$'\r'}
        case "$line" in
            'error id='*)
                SQ_ERROR=${line#error id=}
                SQ_ERROR=${SQ_ERROR%% *}
                [ "$SQ_ERROR" = 0 ]
                return
                ;;
            *) SQ_BODY+=$line ;;
        esac
    done
    SQ_ERROR=timeout
    return 1
}

# Prints the value of key $1 in the first entry of SQ_BODY.
sq_field() {
    local entry=" ${SQ_BODY%%|*} "
    [[ $entry =~ \ $1=([^ ]*)\  ]] && printf '%s' "${BASH_REMATCH[1]}"
}

# True when a socket in this container is bound to UDP port $1.
udp_listening() {
    local hex
    hex=$(printf ':%04X' "$1")
    awk -v want="$hex" 'FNR > 1 && substr($2, length($2) - 4) == want { found = 1 } END { exit !found }' \
        /proc/net/udp /proc/net/udp6 2>/dev/null
}

# The virtual server keeps its UDP port in ts3server.sqlitedb, and
# default_voice_port in ts3server.ini only applies to a new server. When the
# app gets new ports (a server move), move the server to VOICE_PORT.
sync_voice_port() {
    local i sid port status
    case "${VOICE_PORT:-}" in
        '' | *[!0-9]*) log "VOICE_PORT is not a port number"; return 1 ;;
    esac
    for ((i = 0; i < 300; i++)); do
        sq_open && break
        sleep 1
    done
    if [ "$i" -ge 300 ]; then
        log "ServerQuery did not answer on port $QUERY_PORT; voice port not checked"
        return 1
    fi
    sq_escape "$SERVERADMIN_PASSWORD"
    if ! sq_cmd "login serveradmin $SQ_ESCAPED"; then
        log "ServerQuery login failed (error $SQ_ERROR); voice port not checked"
        return 1
    fi
    sq_cmd serverlist || { log "serverlist failed (error $SQ_ERROR)"; return 1; }
    sid=$(sq_field virtualserver_id)
    port=$(sq_field virtualserver_port)
    status=$(sq_field virtualserver_status)
    if [ -z "$sid" ]; then
        log "no virtual server found; nothing to move"
        sq_cmd quit
        return 0
    fi
    if [ "$port" = "$VOICE_PORT" ]; then
        log "voice port: virtual server $sid already uses UDP $VOICE_PORT ($status)"
    else
        sq_cmd "use sid=$sid -virtual" &&
            sq_cmd "serveredit virtualserver_port=$VOICE_PORT" || {
                log "voice port: could not move virtual server $sid from UDP $port to $VOICE_PORT (error $SQ_ERROR)"
                return 1
            }
        # A running server keeps its old socket until it restarts.
        if [ "$status" = online ]; then
            sq_cmd "serverstop sid=$sid" && sq_cmd "serverstart sid=$sid" || {
                log "voice port: could not restart virtual server $sid (error $SQ_ERROR)"
                return 1
            }
        fi
        sq_cmd serverlist || { log "serverlist failed (error $SQ_ERROR)"; return 1; }
        if [ "$(sq_field virtualserver_port)" != "$VOICE_PORT" ]; then
            log "voice port: virtual server $sid still reports UDP $(sq_field virtualserver_port), not $VOICE_PORT"
            return 1
        fi
        log "voice port: moved virtual server $sid from UDP $port to UDP $VOICE_PORT"
    fi
    sq_cmd quit
    exec 3<&-
    if [ "$status" = online ]; then
        for ((i = 0; i < 30; i++)); do
            udp_listening "$VOICE_PORT" && break
            sleep 1
        done
        if [ "$i" -ge 30 ]; then
            log "voice port: nothing is listening on UDP $VOICE_PORT"
            return 1
        fi
        log "voice port: listening on UDP $VOICE_PORT"
    fi
    return 0
}

post_start() {
    require_password
    sync_voice_port || exit 1
    if [ ! -f /app/ts_installed ]; then
        touch /app/ts_installed
        curl -i -H "Accept: application/json" -H "Content-Type:application/json" -X POST "https://api.cylo.io/v1/apps/installed/$INSTANCE_ID"
    fi
    exit 0
}

case "${1:-}" in
    ts3server) run_ts3server ;;
    post-start) post_start ;;
    '') ;;
    *) echo "Usage: $0 [ts3server|post-start]" >&2; exit 2 ;;
esac

# --- container entry point --------------------------------------------------

mkdir -p /run/php/
chown -R teamspeak3:teamspeak3 /run/php/

require_password

# /app is not a volume, so this runs once in every new container (install,
# update and server move). Everything in it can run again on the same /data.
# The installed callback is sent by post-start once the server is up.
if [ ! -f /app/ts_installed ]; then

    mkdir -p /data /app

    cd /data

    TARFILE=teamspeak3-server_linux_amd64-${TS_VERSION}.tar.bz2

    download=0
    if [ ! -e version ]; then
      download=1
    else
      read version <version
      if [ "$version" != "$TS_VERSION" ]; then
        download=1
      fi
    fi

    if [ "$download" -eq 1 ]; then
      echo "Downloading ${TARFILE} ..."
      wget -q --no-check-certificate https://files.teamspeak-services.com/releases/server/${TS_VERSION}/${TARFILE} \
      && tar -j -x -f ${TARFILE} --strip-components=1 \
      && rm -f ${TARFILE} \
      && echo $TS_VERSION >version
    fi

    touch /data/.ts3server_license_accepted

    touch /data/tsoutput

    chown -R teamspeak3:teamspeak3 /data
    chown -R teamspeak3:teamspeak3 /app

cat << EOF > /data/ts3server.ini
machine_id=
default_voice_port=${VOICE_PORT}
voice_ip=
licensepath=
filetransfer_port=${FILE_PORT}
filetransfer_ip=0.0.0.0
query_port=${QUERY_PORT}
query_ip=0.0.0.0, ::
query_ip_whitelist=query_ip_whitelist.txt
query_ip_blacklist=query_ip_blacklist.txt
dbplugin=ts3db_sqlite3
dbpluginparameter=
dbsqlpath=sql/
dbsqlcreatepath=create_sqlite/
dbconnections=10
logpath=logs
logquerycommands=0
dbclientkeepdays=30
logappend=0
query_skipbruteforcecheck=0
query_buffer_mb=20
http_proxy=
license_accepted=1
serverquerydocs_path=serverquerydocs/
query_ssh_ip=0.0.0.0, ::
query_ssh_port=10022
query_protocols=raw,ssh
query_ssh_rsa_host_key=ssh_host_rsa_key
query_timeout=300
EOF

    cd /data
    if [ ! -d /data/ts3web ]; then
      git clone https://github.com/CyloTech/ts3web.git
    fi
    mkdir -p /data/ts3web/temp
    chmod 777 /data/ts3web/icons
    chmod 777 /data/ts3web/templates_c
    chmod -R 777 /data/ts3web/site/backups
    chmod 777 /data/ts3web/temp

    install -m 644 /default.conf /etc/nginx/sites-available/default

# Written whole on every new container, so it follows QUERY_PORT.
cat << EOF > /data/ts3web/config.php.new
<?php
if(!defined("SECURECHECK")) {die(\$lang['error_file_alone']);}

\$server[0]['alias']= "TS3Server";
\$server[0]['ip']= "127.0.0.1";
\$server[0]['tport']= ${QUERY_PORT};

\$cfglang = "en";
\$duration = "100";
\$fastswitch=true;
\$showicons="left";
\$style="new";
\$msgsend_name="TS3Server";
\$show_motd=false;
\$show_version=true;
?>
EOF
    mv -f /data/ts3web/config.php.new /data/ts3web/config.php

# Install Nginx Supervisor Config
cat << EOF > /etc/supervisor/conf.d/nginx.conf
[program:nginx]
command=/usr/sbin/nginx -g "daemon off;"
autostart=true
autorestart=true
priority=10
stdout_events_enabled=true
stderr_events_enabled=true
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
stderr_logfile=/dev/stderr
stderr_logfile_maxbytes=0
EOF

# Install PHP-FPM Supervisor Config
cat << EOF > /etc/supervisor/conf.d/phpfpm.conf
[program:php-fpm]
command = /usr/sbin/php-fpm8.2 --nodaemonize
autostart=true
autorestart=true
priority=5
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
stderr_logfile=/dev/stderr
stderr_logfile_maxbytes=0
EOF

# TeamSpeak: the server itself, and a one-off check of its voice port.
cat << EOF > /etc/supervisor/conf.d/teamspeak3.conf
[program:ts3server]
command = /start-teamspeak3 ts3server
autostart=true
autorestart=true
priority=5
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
stderr_logfile=/dev/stderr
stderr_logfile_maxbytes=0

[program:ts3-post-start]
command = /start-teamspeak3 post-start
autostart=true
autorestart=false
startsecs=0
priority=20
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
stderr_logfile=/dev/stderr
stderr_logfile_maxbytes=0
EOF

fi

exec /usr/bin/supervisord -n -c /etc/supervisor/supervisord.conf
