# TeamSpeak 3 Server 3.13.7-4: the released 3.13.7-2 image with a new start
# script and no built-in ServerQuery admin password.
#
# 3.13.7-2 (repo.cylo.net/teamspeak3:3.13.7-2) is the deployed 3.13.7 image
# with Debian's php8.2 security update; this branch's history up to commit
# b6ce9b9 holds its Dockerfile and release checks. Everything in it is kept
# as it is: the TeamSpeak server, PHP, nginx, the nginx site and the panel.
# 3.13.7-3 was this same Dockerfile with an earlier start script.
#
# The base image sets SERVERADMIN_PASSWORD=Letmein123, which the old start
# script used whenever the variable was missing. Appbox always passes the
# Admin Password from the install form; the variable is now empty unless that
# happens, and start-teamspeak3 refuses to set the server up without it.

FROM repo.cylo.net/teamspeak3@sha256:890ddb400d21e9aa5b6d01f997194a1d9ce1e39ced865af02c7df5eed5270f92

ENV SERVERADMIN_PASSWORD=

COPY --chmod=755 start-teamspeak3.sh /start-teamspeak3
